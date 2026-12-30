"""
Le relais vers les backends. Chaque requête relayée est portée par UN
objet `Call` (backend visé, modèle demandé, endpoint, dialecte du
client) : c'est lui qui écrit la ligne de stats — une fois, quel que
soit le chemin de sortie (relais, 429 local, client parti, backend
éteint) — et qui construit les erreurs à la forme que le client attend.
La porte de quota (`gate`) et le relais (`forward`) sont les mêmes pour
toutes les routes ; `send_upstream` est le seul endroit qui joint un
backend (les tests le remplacent).
"""

import asyncio
import json
import time

import httpx2
from fastapi import Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from ..access import accounts, fairshare
from ..access.auth import auth_required
from ..core.httputil import error_response, merge_headers
from ..core import efforts, settings
from ..core.settings import HOP_BY_HOP, is_exempt, log
from ..storage import stats
from . import activity, anthropic, openai, quotas, responses
from .backends import Backend, backend_offline_message


# En-têtes du dialecte Anthropic : sans sens pour un backend OpenAI, et
# `x-api-key` porte la clé DU PROXY (ou une valeur bidon du client) —
# jamais relayés, auth active ou non.
ANTHROPIC_HEADERS = {"x-api-key", "anthropic-version", "anthropic-beta"}

# L'horloge de la durée d'un flux (relay) : remplacée par un test.
clock = time.monotonic


def clean_headers(request: Request, b: Backend) -> dict:
    # Authorization du client jamais relayé si le backend a sa clé, ni si
    # l'auth proxy est active (le Bearer du client est la clé DU PROXY,
    # elle ne doit pas fuiter vers l'upstream), ni vers le backend d'un
    # compte (son adresse est celle qu'a choisie un compte, peut-être un
    # autre que le client).
    foreign = b.owner is not None
    skip = HOP_BY_HOP | ANTHROPIC_HEADERS | {"x-incognito", "x-conversation"} | (
        {"authorization"} if b.api_key or foreign or auth_required() else set()
    )
    # Auth proxy active : le cookie posé par /ui porte la clé DU PROXY, ou
    # la session OIDC de la page — même raison que l'Authorization, il ne
    # doit pas fuiter en amont.
    if auth_required() or foreign:
        skip = skip | {"cookie"}
    headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in skip
    }
    headers["accept-encoding"] = "identity"
    if b.api_key:
        headers["Authorization"] = f"Bearer {b.api_key}"
    # Ses en-têtes propres, en dernier : ils l'emportent sur ceux du client.
    return merge_headers(headers, b.headers)


def response_headers(upstream: httpx2.Response) -> dict:
    return {
        k: v for k, v in upstream.headers.items()
        if k.lower() not in {"content-length", "content-encoding", "transfer-encoding", "connection"}
    }


def inject_tool_choice(payload: dict, b: Backend) -> bool:
    """Injecte `tool_choice` si le backend le demande et que le client
    n'en a pas mis. Un `tool_choice` explicite n'est jamais écrasé."""
    if b.tool_choice is None:
        return False
    tools = payload.get("tools")
    if isinstance(tools, list) and tools and payload.get("tool_choice") is None:
        payload["tool_choice"] = b.tool_choice
        return True
    return False


def cap_max_tokens(payload: dict, b: Backend) -> bool:
    """Ramène `max_tokens` / `max_completion_tokens` au plafond du
    backend ([backends.<nom>].max_tokens), s'il en a un. Jamais
    augmenté, jamais ajouté s'il est absent."""
    if not b.max_tokens:
        return False
    changed = False
    for key in ("max_tokens", "max_completion_tokens"):
        value = payload.get(key)
        if isinstance(value, int) and value > b.max_tokens:
            payload[key] = b.max_tokens
            changed = True
    return changed


# Ce que seuls les serveurs à gabarit (llama.cpp, vLLM) acceptent, et
# qu'une API stricte (Mistral) refuse : `chat_template_kwargs`, `store`
# (pi, omp), et dans l'historique la réflexion rendue au modèle.
TEMPLATE_MESSAGE_FIELDS = ("reasoning_content", "reasoning")


def fit_fields(payload: dict, b: Backend) -> None:
    """Le corps d'une requête de chat ajusté à ce que le backend accepte.
    Sans [backends.<nom>].chat_template : `chat_template_kwargs`, `store` et
    `reasoning_budget_tokens` retirés, et TEMPLATE_MESSAGE_FIELDS des messages
    de l'historique ; le niveau de réflexion du gabarit devient `reasoning_effort` si le client n'en a pas
    mis (« sans réflexion » n'a pas d'équivalent sûr, refusé par les
    modèles qui ne raisonnent pas : le défaut du backend). Puis
    `reasoning_effort`, et celui de `chat_template_kwargs` qui reste vers
    un backend à gabarit, passent par [backends.<nom>].effort_map. D'un
    backend Anthropic, seules la limite et la réflexion de l'historique sont
    retirées (son adaptateur ne les lit pas, le limiteur les compterait) : il lit les autres
    champs et bâtit son propre corps."""
    if b.api == "anthropic" or not b.chat_template:
        payload.pop("reasoning_budget_tokens", None)
        messages = payload.get("messages")
        if isinstance(messages, list):
            # Des copies : la mémoire des échanges cachés (chat_api) garde
            # ces mêmes messages, pour un autre backend.
            payload["messages"] = [
                {k: v for k, v in msg.items() if k not in TEMPLATE_MESSAGE_FIELDS}
                if isinstance(msg, dict) else msg for msg in messages]
    if b.api == "anthropic":
        return
    if not b.chat_template:
        kwargs = payload.pop("chat_template_kwargs", None)
        payload.pop("store", None)
        effort = efforts.template_effort(kwargs)
        if effort not in ("", "none", "off") and payload.get("reasoning_effort") is None:
            payload["reasoning_effort"] = effort
    efforts.remap(payload, b.effort_map)


# Convention nginx : le client a fermé la connexion avant la réponse.
CLIENT_CLOSED = 499


class Call:
    """Une requête relayée, du routage à la ligne de stats.

    Fixé au routage : le backend, le modèle PRÉFIXÉ tel que le client
    l'a demandé (la clé des stats — vide = rien n'est compté), l'endpoint
    et le dialecte du client. `done()` écrit la ligne UNE fois, quel que
    soit le chemin qui y mène ; `error()` la compte ET construit la
    réponse dans la forme que le client attend."""

    def __init__(self, backend: Backend, model_key: str, endpoint: str,
                 dialect: str = "openai"):
        self.backend = backend
        self.model_key = model_key
        self.endpoint = "/" + endpoint.strip("/")
        self.dialect = dialect
        self.started = time.monotonic()
        self._done = False
        # Le statut compté par done() : ce qu'une réponse construite APRÈS
        # la boucle des outils hébergés doit porter (messages(), en JSON).
        self.status = 0
        # Les places prises dans les fenêtres du limiteur (Limiter.acquire),
        # recalées sur l'usage réel quand la requête est comptée.
        self.tickets: list = []
        if model_key:                 # l'activité en direct (upstream/activity.py)
            activity.begin(self, model_key, backend.name)

    @property
    def plain_model(self) -> str:
        b = self.backend.name
        if self.model_key.lower().startswith(b + "/"):
            return self.model_key[len(b) + 1:]
        return self.model_key

    def done(self, status: int, prompt_tokens: int = 0,
             completion_tokens: int = 0, exact: bool = False,
             streamed: bool = False, cached_tokens: int = 0,
             partial: bool = False, generation: float = 0.0) -> None:
        """`partial` : la réponse a commencé puis s'est interrompue (client
        parti en plein flux → 499, upstream coupé → 502) — ce qui a été
        généré est compté (estimé au besoin), sinon raccrocher juste avant
        la fin ferait passer outre quotas et partage équitable.
        `generation` : la durée du flux d'un seul tour upstream (relay)."""
        if self._done or not self.model_key:
            return
        self._done = True
        self.status = status
        if status < 400 or partial:
            quotas.settle(self.tickets, prompt_tokens + completion_tokens)
        elif 400 <= status < 500 and status not in (429, CLIENT_CLOSED):
            # Refusée par l'amont (422 d'un champ inconnu…) : rien consommé,
            # sa place (la dernière prise) est rendue, sinon la suivante
            # attend la minute entière. Les tours d'avant de la boucle des
            # outils, eux, sont partis. Un 429 garde la sienne (l'amont
            # sature), comme un client parti ou une erreur 5xx (l'amont a pu
            # générer).
            quotas.settle(self.tickets[-1:], 0)
        # Erreur sans `usage` upstream (500, 429 local, client parti…) :
        # rien n'a été consommé de mesurable — des zéros exacts, pas le
        # corps envoyé compté en tokens estimés.
        if status >= 400 and not exact and not partial:
            prompt_tokens = completion_tokens = cached_tokens = 0
            exact = True
        activity.end(self, status, prompt_tokens + completion_tokens)
        stats.record(self.model_key, self.backend.name, self.plain_model,
                     self.endpoint, status, time.monotonic() - self.started,
                     prompt_tokens, completion_tokens, exact, streamed,
                     cached_tokens, generation)
        if shared(self):
            fairshare.charge(fairshare.CLIENT.get(),
                             prompt_tokens + completion_tokens)

    def error(self, status: int, type_: str, message: str,
              headers: dict | None = None) -> JSONResponse:
        self.done(status)
        return error_response(self.dialect, status, type_, message, headers)


async def wait_disconnect(request: Request) -> None:
    """Ne rend la main qu'à la déconnexion du client. Le corps ayant
    déjà été lu, la seule chose que `receive()` puisse encore livrer est
    `http.disconnect` — et il BLOQUE jusque-là, y compris à travers
    BaseHTTPMiddleware (où `request.is_disconnected()`, lui, sonde sous
    un délai si court qu'il ne voit jamais rien)."""
    while True:
        message = await request.receive()
        if message.get("type") == "http.disconnect":
            return


async def drain(gen, call: Call, request: Request) -> bytes | None:
    """Mène `gen` (la boucle des outils hébergés, en JSON) à son terme et
    rend ses octets — ou None si le client raccroche avant : la boucle est
    alors annulée (outils et tours upstream arrêtés) et la requête comptée
    499. Sans cette course, une recherche et ses tours suivants allaient
    au bout pour personne."""
    chunks: list[bytes] = []

    async def collect():
        async for chunk in gen:
            chunks.append(chunk)

    task = asyncio.ensure_future(collect())
    gone = asyncio.ensure_future(wait_disconnect(request))
    try:
        done, _ = await asyncio.wait({task, gone},
                                     return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            task.result()
            return b"".join(chunks)
        if gone.exception() is not None:
            # Surveillance en échec : on attend la boucle sans elle.
            await task
            return b"".join(chunks)
        log.info("client parti pendant la boucle des outils : %s abandonné",
                 call.endpoint)
        call.done(CLIENT_CLOSED)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await gen.aclose()
        return None
    finally:
        gone.cancel()
        if not task.done():
            task.cancel()


def shared(call: Call) -> bool:
    """La requête relève-t-elle du partage équitable ? Pas sur une route
    exemptée du limiteur ([proxy].exempt_paths), ni sur un backend
    `fair_share = false`."""
    return call.backend.fair_share and not is_exempt(call.endpoint)


async def share_of() -> int | None:
    """La part du client de la requête en cours (fairshare) : celle de son
    compte si l'admin l'a réglée (0 = illimitée), sinon la part par
    défaut ([fair_share].tokens_per_hour, 0 = aucune limite). None =
    illimitée."""
    share = fairshare.DEFAULT_SHARE
    uid = fairshare.ACCOUNT.get()
    if uid is not None:
        user = await asyncio.to_thread(accounts.user, uid)
        if user is not None and user.get("share") is not None:
            share = user["share"]
    return share or None


async def share_gate(call: Call, gone) -> bool:
    """Le partage équitable seul : attend que le client de la requête soit
    sous sa part. `gone()` (coroutine) ne rend la main qu'au départ du
    client. Faux = client parti pendant l'attente, déjà compté (499).
    Commun à `gate` et au flux à pings de /v1/messages
    (endpoints.pinged_stream), qui ne peut pas passer par `gate`."""
    client = fairshare.CLIENT.get()
    if client is None or not shared(call):
        return True
    try:
        waited = await fairshare.wait(client, share_of, gone)
    except fairshare.ClientGone:
        log.info("[partage] client parti pendant l'attente : %s "
                 "abandonné", call.endpoint)
        call.done(CLIENT_CLOSED)
        return False
    if waited:
        log.info("[partage] %s relâché après %.1fs d'attente (part "
                 "dépassée, %d tokens sur l'heure)", call.endpoint,
                 waited, fairshare.used(client))
    return True


async def gate(call: Call, request: Request, payload, cost: int) -> Response | None:
    """La porte commune à toutes les routes. None = passer. D'abord le
    partage équitable (fairshare) : un client au-delà de sa part attend
    qu'elle se libère, sans limite de durée ni 429. Puis le quota du
    backend. Sinon la réponse à renvoyer, déjà comptée : 429 local si
    l'attente du quota dépasserait MAX_QUEUE_SECONDS, 499 si le client a
    raccroché pendant l'une ou l'autre attente (la requête n'est PAS partie
    à l'upstream — personne ne lira cette réponse)."""
    if not await share_gate(call, lambda: wait_disconnect(request)):
        return Response(status_code=CLIENT_CLOSED)
    b = call.backend
    b.touch()
    if not b.quotas or is_exempt(call.endpoint):
        return None
    limiter = b.quota_state.get_limiter(payload)  # model dé-préfixé
    try:
        waited = await limiter.acquire(cost, lambda: wait_disconnect(request),
                                       ticket=call.tickets)
    except quotas.QuotaWaitTooLong as exc:
        return quota_error(call, exc, limiter)
    except quotas.ClientGone:
        client_gone(call, limiter)
        return Response(status_code=CLIENT_CLOSED)
    released(call, limiter, waited, cost)
    return None


def quota_error(call: Call, exc: quotas.QuotaWaitTooLong,
                limiter: quotas.Limiter) -> JSONResponse:
    retry_after = max(int(exc.delay), 1)
    log.warning(
        "[%s] quota %s : attente %.0fs > MAX_QUEUE_SECONDS (%ds) → 429 local",
        limiter.name, exc.window_name, exc.delay,
        int(quotas.MAX_QUEUE_SECONDS),
    )
    return call.error(
        429, "rate_limit_exceeded_proxy",
        f"quota {exc.window_name} épuisé pour «{limiter.name}» ; "
        f"réessayer dans ~{retry_after}s",
        headers={"Retry-After": str(retry_after)},
    )


def client_gone(call: Call, limiter: quotas.Limiter) -> None:
    log.info("[%s] client parti pendant l'attente : %s abandonné, "
             "quota préservé", limiter.name, call.endpoint)
    call.done(CLIENT_CLOSED)


def released(call: Call, limiter: quotas.Limiter, waited: float,
             cost: int) -> None:
    if waited:
        log.info(
            "[%s] %s relâché après %.1fs d'attente (~%d tokens)",
            limiter.name, call.endpoint, waited, cost,
        )


def default_tap(status: int, content_type: str):
    return stats.UsageCollector(content_type)


def upstream_auth_message(b: Backend) -> str:
    """Un 401 du backend dit que la clé DU PROXY vers lui manque ou est
    refusée : jamais relayé tel quel — le client (la page, un SDK) le
    prendrait pour SA clé refusée et se déconnecterait. 502 à la place."""
    where = "its account's Configuration → Backends" if b.owner is not None \
        else "the proxy configuration"
    return (f"backend {b.name} rejected the proxy's credentials (upstream "
            f"401): its api_key is missing or invalid in {where}.")


async def send_upstream(call: Call, request: Request, path: str,
                        body: bytes) -> httpx2.Response | JSONResponse:
    """Envoie `body` vers `path` du backend de `call` ; rend la réponse
    upstream ouverte en flux, ou — backend injoignable — la réponse
    d'erreur locale, déjà comptée (503 parlant pour un backend local
    éteint, 502 sinon — et 502 pour un 401 upstream, voir
    upstream_auth_message)."""
    b = call.backend
    quotas.maybe_log_status()
    stream = False
    # Un chat vers un backend OpenAI : par /v1/responses pour un modèle que
    # chat/completions ne sert pas en entier (upstream/responses.py).
    chat = b.api == "openai" and path.strip("/") == "v1/chat/completions"
    if chat and not b.models:
        # Le catalogue dit lesquels : lu une fois (gardé CATALOG_TTL,
        # réponse ou silence), avec l'Authorization du client s'il le faut.
        from .catalog import fetch_models   # import circulaire sinon
        await fetch_models(b, request)
    # Le modèle lu dans le corps : les tours d'une boucle d'outils
    # hébergés passent par un Call muet, sans modèle.
    model = _body_model(body) if chat else ""
    model = b.aliases.get(model, model)
    via_responses = chat and bool(model) and model in b.responses_models
    if b.api == "anthropic":
        req = await _anthropic_request(call, path, body)
        if isinstance(req, JSONResponse):
            return req
        req, stream = req
    elif via_responses:
        req, stream = _responses_request(call, request, body)
    else:
        req = b.client.build_request(
            request.method,
            f"/{path}",
            content=body or None,
            headers=clean_headers(request, b),
            # Un client Anthropic ajoute «?beta=true» et consorts à SES URLs :
            # sans sens pour l'upstream.
            params=request.query_params if call.dialect == "openai" else None,
        )
    upstream = await _send(call, req)
    if isinstance(upstream, JSONResponse):
        return upstream
    if chat and not via_responses and upstream.status_code == 400:
        # Refusé, avec un renvoi vers /v1/responses : rejoué par là, et le
        # modèle retenu. Un autre 400 passe tel quel, son corps déjà lu.
        try:
            excerpt = await upstream.aread()
        except httpx2.HTTPError as exc:
            await upstream.aclose()
            return call.error(502, "proxy_error", f"upstream error body unreadable: {exc}")
        if model and responses.wants_responses(upstream.status_code, excerpt):
            await upstream.aclose()
            b.responses_models.add(model)
            log.info("[%s] %s : chat/completions renvoie vers /v1/responses, "
                     "le modèle y passe désormais", b.name, call.model_key)
            via_responses = True
            req, stream = _responses_request(call, request, body)
            upstream = await _send(call, req)
            if isinstance(upstream, JSONResponse):
                return upstream
        else:
            upstream = openai.Adapted(upstream, False)

    if upstream.status_code == 401:
        excerpt = (await upstream.aread())[:ERROR_EXCERPT]
        await upstream.aclose()
        log.warning("[%s] %s → 401 upstream pour %s (clé du backend "
                    "absente ou refusée) : %s", b.name, call.endpoint,
                    call.model_key,
                    excerpt.decode("utf-8", "replace").replace("\n", " "))
        return call.error(502, "upstream_auth_error",
                          upstream_auth_message(b))

    if b.quotas and call.tickets:
        # Les limites que l'amont annonce, sur le bucket de CETTE requête
        # (la dernière place prise, datée), avant l'adaptateur Anthropic.
        limiter, minute, day, _ = call.tickets[-1]
        b.quota_state.observe(limiter, upstream.headers, (minute or day)[0])
    if b.api == "anthropic":
        upstream = anthropic.Upstream(upstream, stream)
    elif via_responses:
        upstream = responses.Upstream(upstream, stream, turn_scope(b))
        # Une réponse JSON en échec : son statut est connu avant l'envoi.
        try:
            await upstream.prepare()
        except httpx2.HTTPError as exc:
            await upstream.aclose()
            return call.error(502, "proxy_error", f"upstream response unreadable: {exc}")
    elif upstream.status_code < 400 and path.rstrip("/").endswith("chat/completions"):
        # Un `content` en liste (Mistral) ramené à une chaîne, la réflexion
        # en `reasoning_content`.
        upstream = openai.Upstream(upstream)
    if upstream.status_code == 429 and b.quotas:
        b.quota_state.upstream_429 += 1
        log.warning("[%s] 429 reçu du backend malgré le limiteur (%s) : ses "
                    "plafonds sont plus bas que ceux du proxy — voir "
                    "Configuration → Quotas", b.name, call.model_key)
    return upstream


async def _send(call: Call, req) -> httpx2.Response | JSONResponse:
    """La requête envoyée, sa réponse ouverte en flux ; injoignable : la
    réponse d'erreur locale, déjà comptée."""
    b = call.backend
    try:
        return await b.client.send(req, stream=True)
    except httpx2.RequestError as exc:
        # backend sans quota (local) : éteint fait partie du fonctionnement
        # normal → 503 parlant plutôt qu'un 502.
        if not b.quotas:
            return call.error(503, "backend_offline",
                              backend_offline_message(b, exc),
                              headers={"Retry-After": "30"})
        log.error("backend %s injoignable : %s", b.name, exc)
        return call.error(502, "proxy_error", f"upstream unreachable: {exc}")


def _body_model(body: bytes) -> str:
    """Le modèle d'un corps chat/completions (déjà sans préfixe), en
    minuscules ; «» s'il n'y en a pas."""
    try:
        payload = json.loads(body)
    except ValueError:
        return ""
    model = payload.get("model") if isinstance(payload, dict) else None
    return model.lower() if isinstance(model, str) else ""


def turn_scope(b: Backend) -> str:
    """La portée de la réflexion gardée pour être rejouée : le client de
    la requête et le backend (de quel compte, sous quel nom)."""
    return json.dumps([fairshare.CLIENT.get() or "", b.owner or "", b.name])


def _responses_request(call: Call, request: Request, body: bytes):
    """La requête /v1/responses d'un appel chat/completions (corps déjà
    ajusté au backend) : (requête, en flux ?)."""
    try:
        payload = json.loads(body)
    except ValueError:
        payload = {}
    out = responses.to_responses(payload if isinstance(payload, dict) else {},
                                 turn_scope(call.backend))
    return call.backend.client.build_request(
        "POST", responses.PATH, headers=clean_headers(request, call.backend),
        content=json.dumps(out, ensure_ascii=False).encode()), bool(out.get("stream"))


async def _anthropic_request(call: Call, path: str, body: bytes):
    """La requête Messages d'un appel chat/completions vers un backend
    Anthropic : (requête, en flux ?), ou l'erreur locale déjà comptée —
    seul chat/completions se traduit."""
    b = call.backend
    if path.strip("/") != "v1/chat/completions":
        return call.error(404, "not_supported",
                          f"backend «{b.name}» (Anthropic) : seul "
                          "/v1/chat/completions est pris en charge")
    try:
        payload = json.loads(body)
    except ValueError:
        return call.error(400, "invalid_request_error", "corps JSON attendu")
    model = str(payload.get("model") or "").lower()
    if not b.model_caps:
        from .catalog import fetch_models   # import circulaire sinon
        await fetch_models(b)
    out = anthropic.to_messages(payload, b.model_caps.get(model),
                                b.model_max_out.get(model))
    hdrs = b.auth_headers()
    if "block_binding" in (out.get("thinking") or {}):
        # Un anthropic-beta propre au backend est complété, pas remplacé.
        name = next((n for n in hdrs if n.lower() == "anthropic-beta"), "anthropic-beta")
        betas = [x.strip() for x in hdrs.get(name, "").split(",") if x.strip()]
        hdrs[name] = ",".join(dict.fromkeys([*betas, anthropic.BINDING_BETA]))
    return b.client.build_request(
        "POST", "/v1/messages", headers=hdrs,
        content=json.dumps(out, ensure_ascii=False).encode()), bool(out.get("stream"))


# Corps d'une réponse d'erreur upstream retenu pour le log : assez pour
# lire le message, pas plus.
ERROR_EXCERPT = 600


def interrupted(robinet, message: str) -> bytes:
    """Ce que le client lit d'un flux upstream coupé : le `fail` du
    robinet qui traduit (event: error, response.failed, chunk d'erreur),
    ou, en relais direct d'un flux SSE, un chunk d'erreur à la forme
    OpenAI suivi de [DONE]. Rien en JSON : le corps reste tronqué, ce que
    tout lecteur JSON détecte."""
    fail = getattr(robinet, "fail", None)
    if fail is not None:
        return fail(message, 502)
    if getattr(robinet, "sse", False):
        body = {"error": {"message": message, "type": "upstream_error",
                          "code": 502}}
        return (b"data: " + json.dumps(body, ensure_ascii=False).encode()
                + b"\n\ndata: [DONE]\n\n")
    return b""


async def relay(call: Call, upstream: httpx2.Response, robinet,
                prompt_estimate: int):
    """Les octets upstream, passés par le robinet. Le `finally` compte
    aussi les flux interrompus (client parti) ; l'upstream est fermé
    quoi qu'il arrive. Une erreur upstream (4xx/5xx) est loggée avec le
    début de son corps — le client, lui, ne voit souvent qu'un statut."""
    failed = upstream.status_code >= 400
    status, partial = upstream.status_code, False
    excerpt = bytearray()
    # Le premier et le dernier morceau reçus d'un flux : la durée de la
    # génération, hors attente (files, partage équitable) et traitement de
    # l'invite. Un commentaire SSE (ping) ou une ligne vide d'avant le
    # premier token ne la fait pas commencer.
    first: float | None = None
    last = 0.0
    pace = activity.Pace(call)
    try:
        try:
            async for chunk in upstream.aiter_raw():
                now = clock()
                if first is not None or any(
                    not s.startswith(b":")
                    for line in chunk.splitlines() if (s := line.lstrip())
                ):
                    if first is None:
                        first = now
                    last = now
                pace.feed(chunk)
                if failed and len(excerpt) < ERROR_EXCERPT:
                    excerpt += chunk[:ERROR_EXCERPT - len(excerpt)]
                out = robinet.feed(chunk)
                if out:
                    yield out
        except httpx2.HTTPError as exc:
            # Coupure upstream en plein flux (ReadError, ReadTimeout…) : le
            # statut est parti, l'échec se dit dans le flux — sinon le
            # client lirait une réponse tronquée comme complète — et la
            # ligne de stats compte 502, pas le 200 du départ.
            status, partial = 502, True
            log.warning("[%s] %s : flux upstream coupé (%s) : %r",
                        call.backend.name, call.endpoint, call.model_key, exc)
            out = interrupted(robinet, f"upstream stream interrupted: {exc}")
            if out:
                yield out
            return
        out = robinet.finish()
        if out:
            yield out
        if getattr(upstream, "failed", False):
            # La traduction a fini sur une erreur (flux Responses coupé,
            # réponse en échec) : dite au client, comptée 502.
            status, partial = 502, True
    except (asyncio.CancelledError, GeneratorExit):
        # Le client a raccroché en plein flux : 499, ce qui a été généré
        # jusque-là compté. Après la fin de la réponse (un client qui ferme
        # dès `[DONE]`, avant que l'upstream ait clos son flux), il a tout
        # reçu : le statut reste celui de l'upstream.
        if status < 400 and not robinet.complete:
            status, partial = CLIENT_CLOSED, True
        raise
    finally:
        if settings.TRACE and hasattr(robinet, "summary"):
            log.info("[%s] %s → %s", call.backend.name, call.model_key,
                     robinet.summary())
        if failed:
            log.warning(
                "[%s] %s → %d upstream pour %s : %s", call.backend.name,
                call.endpoint, upstream.status_code, call.model_key,
                excerpt.decode("utf-8", "replace").replace("\n", " "),
            )
        prompt, completion, exact = robinet.tokens(prompt_estimate)
        generation = last - first if robinet.sse and first is not None else 0.0
        if status < 400:
            pace.end(last, completion if exact else 0, generation)
        call.done(status, prompt, completion, exact,
                  robinet.sse, robinet.cached(), partial=partial,
                  generation=generation)
        await upstream.aclose()


async def forward(call: Call, request: Request, path: str, body: bytes,
                  tap=default_tap) -> Response:
    """Relaie `body` vers `path` du backend de `call` et rend la réponse
    en flux. `tap(status, content_type)` fabrique le robinet par lequel
    passent les octets upstream : stats.UsageCollector (identité, lit
    l'usage au passage) par défaut, un Translator pour réécrire la
    réponse."""
    upstream = await send_upstream(call, request, path, body)
    if isinstance(upstream, JSONResponse):
        return upstream
    robinet = tap(upstream.status_code, upstream.headers.get("content-type", ""))
    # Filet de sécurité si l'upstream ne renvoie aucun `usage` : même
    # approximation que le limiteur (corps envoyé ≈ tokens d'entrée).
    prompt_estimate = quotas.estimate_chat_cost(body) if body else 0
    return StreamingResponse(
        relay(call, upstream, robinet, prompt_estimate),
        status_code=upstream.status_code,
        headers=response_headers(upstream),
    )
