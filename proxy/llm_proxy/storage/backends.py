"""
Les BACKENDS DES COMPTES : ceux qu'un compte déclare lui-même
(Configuration → Backends), avec [user_backends].enabled. Un nom (le
préfixe de routage, comme celui d'une table [backends.<nom>]), un
protocole (`openai` ou `anthropic`), une adresse, une clé, et des
réglages d'une table [backends.<nom>] : `images` (vide : selon le
protocole), `tokenize_path`, `chat_template`, `effort_map`, `model_efforts`, `tool_choice`
(`force_tool_choice` : "", "auto", "required" ou "none"), `quotas` (le limiteur, upstream/quotas.py) et
`limits` (ses règles, core/limits.py) : ces deux-là posés ou changés par un
admin seulement, gardés ou ôtés par le compte. Ses `headers` (en-têtes
propres, core/httputil.backend_headers) sont des secrets comme la clé : la
page n'en voit que les noms ; une valeur vide garde l'ancienne, sauf si
l'adresse change d'origine ; absents d'une modification, ils restent. Ses
`models` (motifs sans préfixe, vide : tous) bornent ce qu'il expose, à son
compte comme aux autres ; absents d'une modification, ils restent. Désactivé (`enabled` faux), il garde sa clé
et son nom mais n'est plus routé, ni montré aux autres comptes.

  à soi          (`shared` faux) : seul son compte le voit et s'en sert ;
  partagé        (`shared` vrai) : offert à tous les comptes, AVEC la clé
                 de son créateur — les autres la consomment sans la voir.
                 Un backend à soi du même nom le masque pour son compte.

La clé n'est jamais rendue, ni à la page ni à un autre compte. Le nom d'un
backend du TOML est pris (l'appelant le donne : `reserved`) ; deux backends
partagés ne portent pas le même nom. Rangé dans conversations.db, sauvegardé
avec lui ; règles communes aux magasins par compte : owned.py. Les backends
eux-mêmes (client HTTP, routage) : upstream/backends.py.
"""

import json
import re
import secrets
import time
from urllib.parse import urlsplit

from ..core import config, efforts, limits
from ..core.httputil import backend_headers, origin
from . import owned

ENABLED = config.flag("user_backends.enabled", True)
MAX_PER_USER = config.integer("user_backends.max_per_user", 10)
APIS = ("openai", "anthropic")
TOOL_CHOICES = ("", "auto", "required", "none")
MAX_KEY = 4000
# Les modèles exposés : motifs au plus, et leur longueur.
MAX_MODELS = 500
MAX_PATTERN = efforts.MAX_PATTERN
# Un préfixe de routage : « monllama/qwen3 » vise le backend « monllama ».
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}\Z")
# Un chemin sous l'adresse du backend (llama.cpp : « /tokenize »).
TOKENIZE_PATH = re.compile(r"/[A-Za-z0-9._~/-]{0,199}\Z")
_FIELDS = ("id, name, api, url, shared, created, owner, images, tokenize_path, disabled, "
           "quotas, tool_choice, limits, headers, models, chat_template, effort_map, model_efforts")

BackendError = owned.OwnedError


def _table(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS user_backends (
        owner TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL,
        api TEXT NOT NULL, url TEXT NOT NULL, api_key TEXT NOT NULL,
        shared INTEGER NOT NULL, created REAL NOT NULL,
        PRIMARY KEY (owner, id))""")
    owned.add_columns(c, "user_backends", {"images": "INTEGER",
                                           "tokenize_path": "TEXT NOT NULL DEFAULT ''",
                                           "disabled": "INTEGER NOT NULL DEFAULT 0",
                                           "quotas": "INTEGER NOT NULL DEFAULT 0",
                                           "limits": "TEXT NOT NULL DEFAULT '[]'",
                                           "headers": "TEXT NOT NULL DEFAULT '{}'",
                                           "tool_choice": "TEXT NOT NULL DEFAULT ''",
                                           "models": "TEXT NOT NULL DEFAULT '[]'",
                                           "chat_template": "INTEGER NOT NULL DEFAULT 0",
                                           "effort_map": "TEXT NOT NULL DEFAULT '{}'",
                                           "model_efforts": "TEXT NOT NULL DEFAULT '{}'"})
    c.execute("""CREATE TABLE IF NOT EXISTS learned_limits (
        owner TEXT NOT NULL, backend TEXT NOT NULL, model TEXT NOT NULL,
        caps TEXT NOT NULL, updated REAL NOT NULL,
        PRIMARY KEY (owner, backend, model))""")


_run = owned.runner(_table)


def _meta(row) -> dict:
    """Une ligne pour la page, sans clé ; `owner` (le client du créateur)
    sert à le nommer, la route le retire."""
    (bid, name, api, url, shared, created, owner, images, tokenize_path, disabled,
     quotas, tool_choice, rules, headers, models, chat_template, effort_map,
     model_efforts) = row
    return {"id": bid, "name": name, "api": api, "url": url, "shared": bool(shared),
            "enabled": not disabled, "quotas": bool(quotas), "tool_choice": tool_choice,
            "limits": json.loads(rules or "[]"), "models": json.loads(models or "[]"),
            # Les noms seuls : les valeurs sont des secrets, jamais rendues.
            "headers": sorted(json.loads(headers or "{}")),
            "images": None if images is None else bool(images),
            "tokenize_path": tokenize_path, "chat_template": bool(chat_template),
            "effort_map": json.loads(effort_map or "{}"),
            "model_efforts": json.loads(model_efforts or "{}"),
            "created": owned.seconds(created),
            "owner": owner}


def _fields(body, reserved) -> dict:
    """Les champs d'un backend, vérifiés ; `api_key` «» = non donnée."""
    owned.body(body)
    name = str(body.get("name") or "").strip().lower()
    if not NAME.match(name):
        raise BackendError("nom : 1 à 40 caractères parmi a-z, 0-9, « . _ - », "
                           "une lettre ou un chiffre en tête (c'est le préfixe des modèles)")
    if name in reserved:
        raise BackendError(f"« {name} » est le nom d'un backend du proxy")
    api = body.get("api") or "openai"
    if api not in APIS:
        raise BackendError("`api` : " + ", ".join(APIS))
    url = owned.http_url(str(body.get("url") or "").strip().rstrip("/"),
                         "l'adresse du backend, une URL")
    if "@" in urlsplit(url).netloc:
        # L'adresse est montrée (à tous pour un backend partagé) : la clé a
        # son propre champ, jamais l'URL.
        raise BackendError("pas d'identifiants dans l'adresse : la clé a son propre champ")
    key = str(body.get("api_key") or "").strip()
    if len(key) > MAX_KEY:
        raise BackendError("clé trop longue")
    images = body.get("images")
    if images is not None and not isinstance(images, bool):
        raise BackendError("`images` : true, false ou absent (selon le protocole)")
    tokenize = str(body.get("tokenize_path") or "").strip()
    if tokenize and (not TOKENIZE_PATH.match(tokenize) or ".." in tokenize
                     or "//" in tokenize):
        raise BackendError("`tokenize_path` : un chemin sous l'adresse, « /tokenize »")
    chat_template = body.get("chat_template", False)
    if not isinstance(chat_template, bool):
        raise BackendError("`chat_template` : true ou false")
    tool_choice = body.get("tool_choice") or ""
    if tool_choice not in TOOL_CHOICES:
        raise BackendError("`tool_choice` : " + ", ".join(repr(t) for t in TOOL_CHOICES))
    quotas = body.get("quotas", False)
    if not isinstance(quotas, bool):
        raise BackendError("`quotas` : true ou false")
    try:
        effort_map = efforts.effort_map(body.get("effort_map"))
        model_efforts = efforts.model_efforts(body.get("model_efforts"))
        rules = limits.rules(body.get("limits"))
        # Absents : gardés (update) ; une valeur "" : garder l'ancienne.
        heads = body.get("headers")
        if heads is not None:
            backend_headers({n: "x" if v == "" else v for n, v in heads.items()}
                            if isinstance(heads, dict) else heads)
    except ValueError as exc:
        raise BackendError(str(exc))
    # Absents : tous à la création, inchangés à la modification.
    models = body.get("models")
    if models is not None:
        if (not isinstance(models, list) or len(models) > MAX_MODELS
                or not all(isinstance(m, str) and 0 < len(m.strip()) <= MAX_PATTERN
                           for m in models)):
            raise BackendError(f"`models` : une liste d'au plus {MAX_MODELS} motifs "
                               f"de 1 à {MAX_PATTERN} caractères (vide : tous)")
        models = json.dumps(list(dict.fromkeys(m.strip() for m in models)),
                            ensure_ascii=False)
    # Absent : actif à la création, inchangé à la modification.
    enabled = body.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise BackendError("`enabled` : true ou false")
    return {"name": name, "api": api, "url": url, "api_key": key,
            "shared": 1 if body.get("shared") else 0, "disabled": None if enabled is None else int(not enabled),
            "images": None if images is None else int(images), "tokenize_path": tokenize,
            "chat_template": int(chat_template),
            "effort_map": json.dumps(effort_map, ensure_ascii=False),
            "model_efforts": json.dumps(model_efforts, ensure_ascii=False),
            "tool_choice": tool_choice, "quotas": int(quotas),
            "limits": json.dumps(rules, ensure_ascii=False), "headers": heads,
            "models": models}


def _headers(asked: dict, old: dict) -> str:
    """Les en-têtes à ranger : ceux demandés, une valeur vide reprise de
    `old` (absente : erreur)."""
    out = {}
    for name, value in asked.items():
        if not value:
            kept = next((v for n, v in old.items() if n.lower() == name.strip().lower()), None)
            if kept is None:
                raise BackendError(f"`headers` : valeur manquante pour « {name} »")
            value = kept
        out[name.strip()] = value
    return json.dumps(backend_headers(out), ensure_ascii=False)


def _quotas(f: dict, admin: bool, had: tuple = (False, "[]")) -> None:
    """Le limiteur et ses règles ne se posent que par un admin (ils règlent
    l'attente de tous les comptes sur ce backend) ; un backend qui les a
    déjà les garde (`had` : quotas, règles), tant que son adresse reste de
    la même origine, et peut les ôter."""
    if admin:
        return
    if f["quotas"] and not had[0]:
        raise BackendError("les quotas se posent par un admin", 403)
    if f["limits"] not in ("[]", had[1]):
        raise BackendError("les limites se posent par un admin", 403)


def _clash(c, f: dict, owner: str, but: str = "") -> None:
    if owned.taken(c, "user_backends", owner, f["name"], but):
        raise BackendError("un de vos backends porte déjà ce nom")
    if f["shared"] and c.execute(
            "SELECT 1 FROM user_backends WHERE shared = 1 AND name = ? "
            "AND NOT (owner = ? AND id = ?)", (f["name"], owner, but)).fetchone():
        raise BackendError("un backend partagé porte déjà ce nom")


def _one(c, owner: str, bid: str):
    return c.execute(f"SELECT {_FIELDS} FROM user_backends WHERE owner = ? AND id = ?",
                     (owner, bid)).fetchone()


def list_own(owner: str) -> list[dict]:
    """Les backends du compte, sans clé : pour la page."""
    rows = _run(lambda c: c.execute(
        f"SELECT {_FIELDS} FROM user_backends WHERE owner = ? ORDER BY created, id",
        (owner,)).fetchall())
    return [_meta(r) for r in rows]


def list_shared(owner: str) -> list[dict]:
    """Les backends partagés par les AUTRES comptes, actifs, sans clé."""
    rows = _run(lambda c: c.execute(
        f"SELECT {_FIELDS} FROM user_backends WHERE shared = 1 AND disabled = 0 "
        "AND owner != ? "
        "ORDER BY name", (owner,)).fetchall())
    return [_meta(r) for r in rows]


def list_all() -> list[dict]:
    """Les backends de tous les comptes, sans clé : pour l'admin."""
    rows = _run(lambda c: c.execute(
        f"SELECT {_FIELDS} FROM user_backends ORDER BY name, created").fetchall())
    return [_meta(r) for r in rows]


def create(owner: str, body, reserved=frozenset(), admin: bool = False) -> dict:
    f = _fields(body, reserved)
    _quotas(f, admin)
    bid = secrets.token_urlsafe(12)

    def q(c):
        owned.room(c, "user_backends", owner, MAX_PER_USER, "backends")
        _clash(c, f, owner)
        c.execute("INSERT INTO user_backends (owner, id, name, api, url, api_key, shared, "
                  "created, images, tokenize_path, disabled, quotas, tool_choice, limits, "
                  "headers, models, chat_template, effort_map, model_efforts) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (owner, bid, f["name"], f["api"], f["url"], f["api_key"], f["shared"],
                   time.time(), f["images"], f["tokenize_path"], f["disabled"] or 0,
                   f["quotas"], f["tool_choice"], f["limits"], _headers(f["headers"] or {}, {}),
                   f["models"] or "[]", f["chat_template"], f["effort_map"],
                   f["model_efforts"]))
        return _one(c, owner, bid)
    return _meta(_run(q))


def update(owner: str | None, bid: str, body, reserved=frozenset(),
           admin: bool = False) -> dict:
    """Le backend `bid` du compte `owner`, ou de n'importe qui (None : admin,
    qui y pose les quotas par exemple). La clé absente reste (la page ne la
    connaît pas) — sauf si l'adresse change d'origine : elle n'irait pas,
    sans être ressaisie, vers un autre hôte. `enabled` absent : l'état
    reste."""
    owned.check_id(bid, "backend")
    f = _fields(body, reserved)

    def q(c):
        nonlocal owner
        if owner is None:
            row = c.execute("SELECT owner FROM user_backends WHERE id = ?", (bid,)).fetchone()
            owner = row[0] if row else ""
        old = c.execute("SELECT url, api_key, disabled, quotas, limits, headers, models, name "
                        "FROM user_backends "
                        "WHERE owner = ? AND id = ?", (owner, bid)).fetchone()
        if old is None:
            raise BackendError("backend inconnu", 404)
        # L'accord de l'admin vaut pour une adresse : une autre origine ne
        # le garde pas (comme la clé).
        same = origin(old[0]) == origin(f["url"])
        _quotas(f, admin, (bool(old[3]), old[4]) if same else (False, "[]"))
        key = f["api_key"] or ("" if origin(old[0]) != origin(f["url"]) else old[1])
        # Les valeurs gardées suivent la clé : pas vers une autre origine.
        kept = json.loads(old[5] or "{}") if same else {}
        heads = _headers(kept if f["headers"] is None else f["headers"], kept)
        _clash(c, f, owner, bid)
        # Ses limites apprises suivent son nom ; une autre origine, une
        # autre clé ou d'autres en-têtes, un autre compte amont : oubliées.
        if not same or key != old[1] or json.loads(old[5] or "{}") != json.loads(heads):
            c.execute("DELETE FROM learned_limits WHERE owner = ? AND backend = ?",
                      (owner, old[7]))
        elif f["name"] != old[7]:
            c.execute("DELETE FROM learned_limits WHERE owner = ? AND backend = ?",
                      (owner, f["name"]))
            c.execute("UPDATE learned_limits SET backend = ? WHERE owner = ? AND backend = ?",
                      (f["name"], owner, old[7]))
        c.execute("UPDATE user_backends SET name = ?, api = ?, url = ?, api_key = ?, "
                  "shared = ?, images = ?, tokenize_path = ?, disabled = ?, quotas = ?, "
                  "tool_choice = ?, limits = ?, headers = ?, models = ?, chat_template = ?, "
                  "effort_map = ?, model_efforts = ? "
                  "WHERE owner = ? AND id = ?",
                  (f["name"], f["api"], f["url"], key, f["shared"], f["images"],
                   f["tokenize_path"], old[2] if f["disabled"] is None else f["disabled"],
                   f["quotas"], f["tool_choice"], f["limits"], heads,
                   old[6] if f["models"] is None else f["models"], f["chat_template"],
                   f["effort_map"], f["model_efforts"], owner, bid))
        return _one(c, owner, bid)
    return _meta(_run(q))


def delete(owner: str | None, bid: str) -> int:
    """Le backend `bid` du compte `owner`, ou de n'importe qui (None :
    admin), avec les limites apprises de ses réponses."""
    owned.check_id(bid, "backend")

    def q(c):
        rows = c.execute("SELECT owner, name FROM user_backends WHERE id = ?"
                         + ("" if owner is None else " AND owner = ?"),
                         (bid,) if owner is None else (bid, owner)).fetchall()
        for o, name in rows:
            c.execute("DELETE FROM learned_limits WHERE owner = ? AND backend = ?", (o, name))
            c.execute("DELETE FROM user_backends WHERE owner = ? AND id = ?", (o, bid))
        return len(rows)
    return _run(q)


# ── les limites apprises ────────────────────────────────────────────────
# Les plafonds qu'annoncent les en-têtes des réponses d'un backend à quotas
# (upstream/quotas.py), par modèle : gardés d'un démarrage à l'autre.
# `owner` : le compte du backend, «» pour un backend du TOML.

def learned(owner: str, backend: str) -> dict[str, dict]:
    """{modèle : {rpm, tpm, rpd, tpd}} appris pour ce backend. BLOQUANT."""
    rows = _run(lambda c: c.execute(
        "SELECT model, caps FROM learned_limits WHERE owner = ? AND backend = ?",
        (owner, backend)).fetchall())
    out = {}
    for model, caps in rows:
        try:
            got = json.loads(caps)
        except ValueError:
            continue
        caps = {k: v for k, v in got.items() if k in ("rpm", "tpm", "rpd", "tpd")
                and isinstance(v, int) and not isinstance(v, bool) and v > 0} \
            if isinstance(got, dict) else {}
        if caps:
            out[model] = caps
    return out


def learn(owner: str, backend: str, model: str, caps: dict,
          account: bool = True) -> None:
    """Les plafonds appris d'un modèle, remplacés. BLOQUANT. Ceux d'un
    backend de compte (`account`) qui n'existe plus sous ce nom (supprimé,
    renommé pendant qu'une réponse arrivait) ne sont pas rangés."""
    _run(lambda c: c.execute(
        "INSERT OR REPLACE INTO learned_limits (owner, backend, model, caps, updated) "
        "SELECT ?, ?, ?, ?, ? WHERE ? OR EXISTS (SELECT 1 FROM user_backends "
        "WHERE owner = ? AND name = ?)",
        (owner, backend, model, json.dumps(caps), time.time(), not account, owner, backend)))


def rows() -> list[dict]:
    """Les backends actifs des comptes, clés COMPRISES : pour le routage
    (upstream/backends.py) seulement. BLOQUANT."""
    got = _run(lambda c: c.execute(
        "SELECT owner, id, name, api, url, api_key, shared, images, tokenize_path, "
        "quotas, tool_choice, limits, headers, models, chat_template, effort_map, "
        "model_efforts FROM user_backends "
        "WHERE disabled = 0 "
        "ORDER BY created, id").fetchall())
    return [{"owner": o, "id": i, "name": n, "api": a, "url": u, "api_key": k,
             "shared": bool(s), "images": None if im is None else bool(im),
             "tokenize_path": t, "chat_template": bool(ct), "effort_map": json.loads(em or "{}"),
             "model_efforts": json.loads(me or "{}"),
             "quotas": bool(q), "tool_choice": tc,
             "limits": json.loads(lim or "[]"), "headers": json.loads(h or "{}"),
             "models": json.loads(m or "[]")}
            for o, i, n, a, u, k, s, im, t, q, tc, lim, h, m, ct, em, me in got]
