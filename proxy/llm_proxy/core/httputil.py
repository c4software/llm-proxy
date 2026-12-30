"""
Ce que toutes les routes partagent pour parler HTTP : la forme des
erreurs (OpenAI ou Anthropic, selon le client), la lecture d'un corps
JSON, et l'exigence d'un corps JSON sur les routes /ui qui écrivent.
Ne connaît que FastAPI : la forme d'erreur Anthropic est définie ici.
"""

import json
import re
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse


# Types d'erreur de l'API Anthropic par statut HTTP.
ERROR_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
    500: "api_error",
    529: "overloaded_error",
}


def error_type(status: int) -> str:
    if status in ERROR_TYPES:
        return ERROR_TYPES[status]
    return "api_error" if status >= 500 else "invalid_request_error"


def error_body(message: str, type_: str) -> dict:
    return {"type": "error", "error": {"type": type_, "message": message}}


CONTEXT_FULL = "context_length_exceeded"

# Ce qu'un backend sans ce code dit d'un prompt plus long que son contexte
# (llama.cpp, vLLM, Mistral). Un `max_tokens` trop grand n'en est pas un.
_FULL = re.compile(r"context.{0,20}(length|window|size)|exceeds?.{0,60}context"
                   r"|prompt.{0,40}(too long|longer than)|input tokens exceed", re.I)
_OUTPUT = re.compile(r"max_(completion_|output_)?tokens", re.I)


def context_full(error, status: int) -> bool:
    """L'erreur d'un backend (`error` : son objet ou son message) dit-elle le
    contexte plein ? Claude Code et Codex la traitent à part, si elle leur
    est dite dans leurs mots."""
    if isinstance(error, dict):
        if error.get("code") == CONTEXT_FULL:
            return True
        error = error.get("message")
    return status in (400, 413, 422, 500) and isinstance(error, str) \
        and bool(_FULL.search(error)) and not _OUTPUT.search(error)


def path_of(request: Request) -> str:
    """Le chemin demandé, celui que lit le routage. Jamais `request.url.path`
    pour décider d'un droit : cette adresse se recompose avec l'en-tête Host,
    qu'écrit le client — « Host: h/healthz? » y remplacerait le chemin."""
    return request.scope["path"]


# Le jeton d'un lien (fichier, webhook, partage) vaut droit d'accès.
_LINK = re.compile(r"(/+(?:v1/+files|hooks|share)/+).+", re.I | re.S)


def logged_path(request: Request) -> str:
    """Le chemin demandé, pour le journal : sans le jeton d'un lien."""
    return _LINK.sub(r"\1…", path_of(request))


def dialect_of(request: Request) -> str:
    """Forme des erreurs attendue par le client : «anthropic» si la
    requête vient d'un SDK Anthropic (il pose `anthropic-version` sur
    chaque appel) ou vise /v1/messages ; «openai» sinon."""
    if path_of(request).startswith("/v1/messages") \
            or "anthropic-version" in request.headers:
        return "anthropic"
    return "openai"


def error_response(dialect: str, status: int, type_: str, message: str,
                   headers: dict | None = None) -> JSONResponse:
    """L'UNIQUE constructeur d'erreur : {"error": {message, type}} pour
    un client OpenAI, {"type": "error", "error": {type, message}} pour
    un client Anthropic. `type_` est le type OpenAI (celui des logs et
    de la doc) ; côté Anthropic le type se déduit du statut."""
    if dialect == "anthropic":
        body = error_body(message, error_type(status))
    else:
        body = {"error": {"message": message, "type": type_}}
    return JSONResponse(body, status_code=status, headers=headers)


def parse_json(raw: bytes):
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def json_only(request: Request) -> JSONResponse | None:
    """Une route /ui qui ÉCRIT ou DÉPENSE exige un corps JSON : un
    formulaire d'une page tierce ne peut pas en envoyer sans requête
    préliminaire CORS, que le proxy ne sert pas : c'est ce qui la ferme
    aux autres sites (la session est SameSite=Lax, pour le retour OIDC)."""
    ct = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ct != "application/json":
        return error_response("openai", 415, "invalid_request_error",
                              "corps JSON attendu (content-type: "
                              "application/json)")
    return None


def anthropic_disabled(dialect: str) -> JSONResponse:
    return error_response(
        dialect, 404, "unknown_route",
        "surface Anthropic désactivée sur ce proxy ([anthropic].enabled "
        "dans config.toml)",
    )


def responses_disabled() -> JSONResponse:
    return error_response(
        "openai", 404, "unknown_route",
        "surface Responses désactivée sur ce proxy ([responses].enabled "
        "dans config.toml)",
    )


def origin(url: str) -> tuple:
    """(schéma, hôte, port) d'une URL, port par défaut compris : ce qui doit
    rester le même pour qu'un jeton la suive (une redirection, une source
    de dépôts modifiée). Un port illisible compte pour None."""
    p = urlsplit(url)
    try:
        port = p.port
    except ValueError:
        port = None
    return (p.scheme.lower(), (p.hostname or "").lower(),
            port or (443 if p.scheme.lower() == "https" else 80))


# ── En-têtes propres à un backend ([backends.<nom>.headers], backends des
# comptes) : ajoutés à chaque requête vers lui, en dernier.
HEADER_NAME_MAX, HEADER_VALUE_MAX, MAX_HEADERS = 64, 2000, 20
# Ceux que le proxy règle lui-même (transport, corps).
RESERVED_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailer", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
    "content-type", "content-encoding", "accept-encoding",
})


def backend_headers(value) -> dict[str, str]:
    """Les en-têtes propres d'un backend, vérifiés : {nom: valeur}, noms de
    jetons HTTP, valeurs en ASCII imprimable (tabulation admise : ni retour
    à la ligne, ni accent, que la bibliothèque HTTP refuserait à chaque
    requête). Lève ValueError, au message lisible."""
    if value in (None, ""):
        return {}
    if not isinstance(value, dict) or len(value) > MAX_HEADERS:
        raise ValueError(f"`headers` : une table de {MAX_HEADERS} en-têtes au plus")
    out: dict[str, str] = {}
    for name, v in value.items():
        name = str(name).strip()
        if not name or len(name) > HEADER_NAME_MAX or not all(
                c.isalnum() or c in "-_." for c in name) or not name.isascii():
            raise ValueError(f"`headers` : nom d'en-tête invalide {name!r}")
        if name.lower() in RESERVED_HEADERS:
            raise ValueError(f"`headers` : « {name} » est réglé par le proxy")
        if any(n.lower() == name.lower() for n in out):
            raise ValueError(f"`headers` : « {name} » en double")
        if not isinstance(v, str) or len(v) > HEADER_VALUE_MAX or not all(
                c == "\t" or " " <= c <= "~" for c in v):
            raise ValueError(f"`headers` : valeur invalide pour « {name} »")
        out[name] = v
    return out


def merge_headers(base: dict, extra: dict) -> dict:
    """`base` complété par `extra`, qui l'emporte (noms comparés sans
    casse)."""
    if not extra:
        return base
    lowered = {n.lower() for n in extra}
    return {**{k: v for k, v in base.items() if k.lower() not in lowered}, **extra}
