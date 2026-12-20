"""
Le TOUR d'un message reçu par un webhook entrant (webhook_routes.py),
mené par le proxy lui-même, sans navigateur :

  1. la conversation du webhook (une nouvelle, ou toujours la même) reçoit
     le message, marqué `webhook`, et une réponse « en cours »
     (`serverTurn`) : la page affiche les deux. En PASSE PLAT (`target`
     « none »), rien n'est rangé : le modèle ne reçoit que ce message, et
     sa réponse ne va qu'aux sortants ;
  2. le modèle répond : /ui/chat/completions appelé EN INTERNE, au nom
     du compte qui a créé le webhook (ses statistiques, sa part du partage
     équitable, sa mémoire d'outils), avec ses outils HÉBERGÉS seulement
     — ceux de la page (navigateur, appareil) n'existent pas ici ;
  3. la réponse prend la place de celle « en cours » (une erreur aussi :
     rien n'y reste), puis part vers le webhook sortant
     de l'entrant (`reply`) et vers le `response_url` du message, s'il en
     donne un (les commandes slash de Slack).

Le modèle ne reçoit que le MESSAGE REÇU, précédé du prompt système (celui
du webhook s'il en a un, sinon celui de la conversation) : jamais les tours
précédents de la conversation, même « toujours la même ». Chaque message
est une demande à part ; la conversation sert à les ranger et à les
relire dans la page (qui, elle, reprend tout l'historique si l'on y écrit).

Le même tour sert aux RAPPELS (ui/reminder_turn.py) : `scheduled`, avec
leur Origin (le marqueur des messages, où garder la conversation dédiée,
le texte présenté au modèle).

Un tour dans une conversation EXISTANTE (Origin.history : une tâche
longue, un rappel qui y écrit) lit la réponse en flux et en range
l'avancement dans la réponse « en cours » toutes les PROGRESS_SECONDS :
texte, raisonnement et appels d'outils hébergés, à la forme de ceux de
la page (Live) ; la page, qui relit une conversation changée, le montre
au fil du tour.

Deux messages d'un même webhook « toujours la même conversation » sont
rangés l'un après l'autre. Les enregistrements suivent la révision de la
conversation (conversations.py) : un autre onglet qui l'a changée
entre-temps ne perd rien, le tour relit et ajoute à la suite.
"""

import asyncio
import json
import contextlib
from contextlib import asynccontextmanager
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import NamedTuple

from fastapi import Request
from fastapi.responses import StreamingResponse

from ..access import accounts, fairshare, oidc
from ..access.auth import account_owner, auth_required, toml_digests
from ..core.settings import INCOGNITO, log
from ..storage import conversations, stats, webhooks
from ..surfaces import chat_api
from ..surfaces.endpoints import chat
from ..tools import reminder, webhook as slack
from ..tools.contract import ToolError
from ..upstream.backends import route_backend
from ..upstream.catalog import accepts_images
from . import chat_history
from .dashboard import UI_CHAT_MODEL, chat_tool_groups

ROUTE = "/ui/chat/completions"
SAVE_TRIES = 5
# Un verrou par webhook « toujours la même conversation » ; retiré quand le
# webhook est supprimé (forget).
_locks: dict[tuple[str, str], asyncio.Lock] = {}
# Les conversations où un tour programmé est mené (scheduled) : (verrou, tours).
_conv_locks: dict[tuple[str, str], list] = {}
STREAM_WAIT = 600.0           # s : une réponse du navigateur attendue, au plus
STREAM_POLL = 10.0            # s : entre deux regards
STOPPED = "arrêtée"
PROGRESS_SECONDS = 4.0        # s : l'avancement d'un tour rangé, au plus souvent


class Origin(NamedTuple):
    """D'où vient un tour mené par le proxy. `kind` : la clé qui marque la
    question, la réponse « en cours » et la conversation créée (la page
    l'affiche) ; `keep(owner, id, cid)` : garde la conversation dédiée
    (BLOQUANT) ; `frame(text)` : le message tel que le modèle le reçoit ;
    `inherit` : faute des siens, le prompt système et les outils de la
    conversation (un webhook), ou rien (un rappel, figé à sa création) ;
    `mark` : ce qui s'ajoute à la marque de la question (la page la rejoue
    d'après elle) ; `history` : le tour a lieu dans une conversation qui
    EXISTE (jamais recréée), le modèle en reçoit tout l'historique
    (chat_history), comme la page l'enverrait, et la réponse y est rangée
    ENTIÈRE (le texte d'avant les outils compris : le tour suivant la
    renvoie telle quelle, et la mémoire des échanges d'outils la
    reconnaît) ; `tools` : des types d'outils hébergés ajoutés d'office
    (une tâche : finish_task, clock)."""
    kind: str
    keep: Callable[[str, str, str], None]
    frame: Callable[[str], str] = lambda text: text
    inherit: bool = True
    mark: Mapping = MappingProxyType({})
    history: bool = False
    tools: tuple = ()


WEBHOOK = Origin("webhook", webhooks.set_conversation)


def _uid() -> str:
    return uuid.uuid4().hex[:16]


def _now() -> int:
    return round(time.time() * 1000)


# ── le compte au nom duquel le proxy répond ─────────────────────────────

def still_allowed(owner: str, hook: dict) -> bool:
    """Le créateur du webhook peut-il encore dépenser ? Compte actif, clé
    du TOML encore là ; un proxy devenu fermé refuse ce qui a été créé
    ouvert. BLOQUANT."""
    if not auth_required():
        return True
    if hook.get("account") is not None:
        user = accounts.user(hook["account"])
        return user is not None and user["role"] in accounts.ACTIVE \
            and account_owner(user["id"]) == owner
    if not owner or owner not in toml_digests():
        return False
    # Une clé du TOML rattachée depuis à un compte suit son état (auth.key_client).
    link = accounts.bound(owner) if oidc.ENABLED else None
    return link is None or link["active"]


def models_of(owner: str, hook: dict) -> frozenset | None:
    """Les modèles permis du créateur (None : tous). BLOQUANT."""
    if hook.get("account") is not None:
        user = accounts.user(hook["account"])
        return accounts.frozen(user["models"]) if user else frozenset()
    link = accounts.bound(owner) if oidc.ENABLED else None
    return link["models"] if link else None


async def _act_as(owner: str, hook: dict) -> None:
    """Ce que le middleware poserait (auth.identify) pour le créateur, dans
    la tâche du tour : avant de fabriquer le corps (les backends du compte,
    ses modèles permis)."""
    if auth_required():
        models = await asyncio.to_thread(models_of, owner, hook)
        stats.CLIENT.set(hook.get("api_key_id") or owner)
        fairshare.CLIENT.set(owner)
        fairshare.ACCOUNT.set(hook.get("account"))
        accounts.MODELS.set(models)


def _request(body: bytes) -> Request:
    """Une requête du chat de la page, fabriquée : le corps, puis un client
    qui ne raccroche jamais (relaying.drain attend sa déconnexion)."""
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": ROUTE,
             "raw_path": ROUTE.encode(), "root_path": "", "query_string": b"",
             "headers": [(b"content-type", b"application/json"),
                         (b"user-agent", slack.USER_AGENT.encode())],
             "client": ("127.0.0.1", 0), "server": ("webhook", 80), "state": {}}
    return Request(scope, receive)


@dataclass
class Live:
    """Une réponse lue au fil du flux de la page (SSE de
    /ui/chat/completions), à la forme d'un message de la page : ce que
    font chat/stream.js (take) et chat/turn.js (hostedCut). `tools` :
    les appels d'outils hébergés (`x_hosted_tool`) ; `cuts` : où le texte
    s'interrompt pour eux."""
    content: str = ""
    reasoning: str = ""
    tools: list = field(default_factory=list)
    cuts: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    usage: dict | None = None
    finish: str = ""
    error: str = ""
    status: int | None = None
    changed: bool = False         # ce qui s'affiche a changé depuis le dernier avancement

    def take(self, doc: dict) -> None:
        err = doc.get("error")
        if err:
            self.error = err if isinstance(err, str) else \
                str((err.get("message") if isinstance(err, dict) else "") or "erreur du proxy")
            code = err.get("code") if isinstance(err, dict) else None
            self.status = code if isinstance(code, int) and not isinstance(code, bool) else 0
            return
        if isinstance(doc.get("usage"), dict):
            self.usage = doc["usage"]
        for choice in doc.get("choices") or []:
            d = choice.get("delta") if isinstance(choice, dict) else None
            if not isinstance(d, dict):
                continue
            if isinstance(d.get("content"), str) and d["content"]:
                self.content += d["content"]
                self.changed = True
            thought = d.get("reasoning_content") or d.get("reasoning")
            if isinstance(thought, str) and thought:
                self.reasoning += thought
                self.changed = True
            ev = d.get("x_hosted_tool")
            if isinstance(ev, dict):
                self.changed = True
                known = next((t for t in self.tools if t.get("id") == ev.get("id")), None)
                if known is not None:
                    known.update(ev)
                else:
                    self.tools.append(dict(ev))
                    self._cut()
            for a in d.get("annotations") or []:
                cite = a.get("url_citation") if isinstance(a, dict) else None
                if isinstance(cite, dict) and cite.get("url") \
                        and not any(s["url"] == cite["url"] for s in self.sources):
                    self.sources.append({"url": cite["url"], "title": cite.get("title") or cite["url"]})
                    self.changed = True
            if choice.get("finish_reason"):
                self.finish = choice["finish_reason"]

    def _cut(self) -> None:
        """Un appel de plus : la coupure du texte avant lui (hostedCut),
        en unités UTF-16 comme les longueurs de la page."""
        here = {"reasoningEnd": _js_len(self.reasoning), "contentEnd": _js_len(self.content),
                "toolsEnd": len(self.tools)}
        last = self.cuts[-1] if self.cuts else None
        if last and last["reasoningEnd"] == here["reasoningEnd"] \
                and last["contentEnd"] == here["contentEnd"] \
                and last["toolsEnd"] == here["toolsEnd"] - 1:
            last["toolsEnd"] = here["toolsEnd"]
        else:
            self.cuts.append(here)

    def shown(self) -> dict:
        """Ce qu'un message de la page en garde."""
        return {"content": self.content, "reasoning": self.reasoning,
                "tools": self.tools, "cuts": self.cuts, "sources": self.sources}


def _js_len(text: str) -> int:
    """La longueur d'un texte pour la page (String.length : unités UTF-16)."""
    return len(text.encode("utf-16-le")) // 2


async def _read(response: StreamingResponse,
                progress: Callable[[Live], Awaitable[bool]] | None) -> dict:
    """Le flux de la page lu jusqu'au bout ; `progress(live)` au plus
    toutes les PROGRESS_SECONDS, quand ce qui s'affiche a changé. Un corps
    qui n'est pas un flux (un backend qui ignore `stream`) : lu comme une
    réponse entière."""
    live, buf, raw = Live(), b"", bytearray()
    seen = False
    last = time.monotonic()

    def lines(text: bytes) -> None:
        nonlocal seen
        for line in text.split(b"\n"):
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            seen = True
            try:
                doc = json.loads(line[5:])
            except ValueError:            # [DONE], ou un morceau illisible
                continue
            if isinstance(doc, dict):
                live.take(doc)

    async for chunk in response.body_iterator:
        chunk = chunk if isinstance(chunk, bytes) else chunk.encode()
        if not seen:
            raw += chunk
        buf += chunk
        head, _, buf = buf.rpartition(b"\n")
        lines(head)
        if progress is not None and live.changed and time.monotonic() - last >= PROGRESS_SECONDS:
            last = time.monotonic()
            if await progress(live):
                live.changed = False
    lines(buf)
    if response.background is not None:
        await response.background()
    if not seen:
        return _whole(response.status_code, bytes(raw))
    if live.error:
        return {"error": live.error, "status": live.status, **live.shown()}
    return {**live.shown(), "whole": live.content, "usage": live.usage,
            "cut": "length" if live.finish == "length" else "", "error": ""}


async def complete(owner: str, hook: dict, body: dict,
                   progress: Callable[[Live], Awaitable[bool]] | None = None) -> dict:
    """Le corps chat/completions envoyé comme par la page, au nom du
    créateur (_act_as, posé avant) → {content, whole, reasoning, usage,
    sources, cut, error, status} ; `status` : celui d'un échec (0 :
    panne). En flux (`body["stream"]`), aussi `tools` et `cuts` (Live),
    et `progress(live)` reçoit l'avancement en route (→ vrai s'il est
    rangé ; sinon il sera redonné)."""
    # Le tour est mené sans navigateur : l'outil `reminder` n'y programme rien.
    reminder.HEADLESS.set(True)
    request = _request(json.dumps(body, ensure_ascii=False).encode())
    request.state.owner = owner
    response = await chat(request, page=True)
    if body.get("stream") and isinstance(response, StreamingResponse) \
            and response.status_code < 400:
        return await _read(response, progress)
    if isinstance(response, StreamingResponse):
        raw = b"".join([c if isinstance(c, bytes) else c.encode()
                        async for c in response.body_iterator])
    else:
        raw = bytes(response.body or b"")
    if response.background is not None:
        await response.background()
    return _whole(response.status_code, raw)


def _whole(status: int, raw: bytes) -> dict:
    """Une réponse entière (hors flux) de la page → le dict de complete."""
    try:
        j = json.loads(raw)
    except ValueError:
        j = None
    if status >= 400 or not isinstance(j, dict) or "choices" not in j:
        err = j.get("error") if isinstance(j, dict) else None
        message = (err.get("message") if isinstance(err, dict) else err) or f"HTTP {status}"
        return {"error": str(message), "status": status}
    choice = (j.get("choices") or [{}])[0] or {}
    msg = choice.get("message") or {}
    sources = []
    for a in msg.get("annotations") or []:
        cite = a.get("url_citation") if isinstance(a, dict) else None
        if isinstance(cite, dict) and cite.get("url") \
                and not any(s["url"] == cite["url"] for s in sources):
            sources.append({"url": cite["url"], "title": cite.get("title") or cite["url"]})
    # Le texte écrit après les outils (x_final_content) : celui d'avant
    # (« je vais lire le dépôt ») n'est pas la réponse. Faute de lui, tout.
    return {"content": msg.get("x_final_content") or msg.get("content") or "",
            "whole": msg.get("content") or "",
            "reasoning": msg.get("reasoning_content") or msg.get("reasoning") or "",
            "usage": j.get("usage"), "sources": sources,
            "cut": "length" if choice.get("finish_reason") == "length" else "",
            "error": ""}


# ── la conversation ─────────────────────────────────────────────────────

def new_doc(hook: dict, cid: str, text: str, model: str, kind: str = "webhook") -> dict:
    """Une conversation neuve, comme ChatStore.newConv la ferait."""
    first = " ".join(text.split())
    now = _now()
    return {"id": cid, "title": (f"{hook['name']} · {first[:50]}"
                                 + ("…" if len(first) > 50 else "")),
            "created": now, "updated": now, "model": model,
            # Le prompt système du WEBHOOK n'est pas celui de la conversation :
            # il ne sert qu'à ses tours (_messages le lit sur le webhook), et
            # une conversation ouverte ensuite dans la page n'en hérite pas.
            "system": "", "temperature": None,
            "showReasoning": True, "tools": list(hook.get("tools") or []),
            "reasoning": "auto", "imageCount": 1, "imageSteps": 0,
            "imageLora": "", "imageAlone": False, "incognito": False,
            kind: hook["id"], "messages": []}


def _append(owner: str, cid: str, fresh, added: list[dict]) -> dict:
    """Ajoute `added` à la fin de la conversation (créée par `fresh()` si
    elle n'existe pas ; `fresh` None : HistoryError 404), sur sa dernière
    révision. → le document enregistré. BLOQUANT."""
    for _ in range(SAVE_TRIES):
        doc = conversations.get(owner, cid)
        base = 0
        if doc is None and fresh is None:
            raise conversations.HistoryError("conversation supprimée", 404)
        if doc is None:
            doc = fresh()
        else:
            base = doc.pop("rev", 0)
        doc.setdefault("messages", []).extend(added)
        doc["updated"] = _now()
        try:
            conversations.save(owner, cid, doc, base)
            return doc
        except conversations.Conflict:
            continue
    raise conversations.HistoryError("conversation modifiée sans cesse ailleurs", 409)


def _replace(owner: str, cid: str, question: str, message: dict) -> bool:
    """La réponse « en cours » (même id que `message`) remplacée, sur la
    dernière révision. Retirée entre-temps, la réponse est ajoutée à la
    fin — sauf si sa QUESTION a disparu aussi (message modifié, réponse
    écrasée par la page) : rien n'est ajouté. → faux si rien n'est rangé
    (conversation supprimée, question retirée). BLOQUANT."""
    for _ in range(SAVE_TRIES):
        doc = conversations.get(owner, cid)
        if doc is None:
            return False
        base = doc.pop("rev", 0)
        msgs = doc.setdefault("messages", [])
        ids = [m.get("id") if isinstance(m, dict) else None for m in msgs]
        if message["id"] in ids:
            msgs[ids.index(message["id"])] = message
        elif question in ids:
            msgs.append(message)
        else:
            return False
        doc["updated"] = _now()
        try:
            conversations.save(owner, cid, doc, base)
            return True
        except conversations.Conflict:
            continue
    raise conversations.HistoryError("conversation modifiée sans cesse ailleurs", 409)


def _show(owner: str, cid: str, message: dict) -> bool:
    """L'avancement d'une réponse « en cours » (même id que `message`) :
    rangé sur la révision lue, si elle l'est encore — jamais ajouté, jamais
    sur une réponse déjà rangée, et une révision concurrente l'emporte (le
    tour rangera la suite). → vrai s'il est rangé. BLOQUANT."""
    doc = conversations.get(owner, cid)
    if doc is None:
        return False
    base = doc.pop("rev", 0)
    msgs = doc.get("messages") or []
    i = next((i for i, m in enumerate(msgs)
              if isinstance(m, dict) and m.get("id") == message["id"]), None)
    if i is None or not msgs[i].get("serverTurn"):
        return False
    msgs[i] = message
    doc["updated"] = _now()
    try:
        conversations.save(owner, cid, doc, base)
    except conversations.Conflict:
        return False
    return True


def _messages(hook: dict, doc: dict | None, text: str) -> list[dict]:
    """L'échange envoyé au modèle : le prompt système (du webhook, sinon de
    la conversation) et le seul message reçu — jamais l'historique."""
    system = (hook.get("system") or (doc or {}).get("system") or "").strip()
    return ([{"role": "system", "content": system}] if system else []) \
        + [{"role": "user", "content": text}]


def _pick_model(hook: dict, asked: str, doc: dict | None) -> str:
    if asked and hook.get("model_override"):
        return asked
    return hook.get("model") or (doc or {}).get("model") or UI_CHAT_MODEL or asked


def declarable(wanted) -> list[str]:
    """Les types d'outils à déclarer, comme la page le ferait : ceux des
    outils hébergés ACTIFS du chat (dashboard.chat_tool_groups), rien si le
    chat n'en présente pas ([chat].hosted_tools) — un outil déclaré mais
    inactif vaudrait un 400. Jamais `reminder` : un tour mené par le proxy
    ne s'en sert pas (HEADLESS)."""
    if not chat_api.ENABLED:
        return []
    active = {g["type"] for g in chat_tool_groups()} - {reminder.NAME}
    return [t for t in wanted if isinstance(t, str) and t in active]


async def _sees_images(model: str) -> bool:
    """Le modèle voit-il les images de l'historique (catalog.accepts_images) ?"""
    backend = route_backend({"model": model})
    return backend is not None and await accepts_images(backend, model[len(backend.name) + 1:])


def _body(doc: dict, model: str, messages: list[dict], tool_types: list[str],
          stream: bool = False) -> dict:
    body = {"model": model, "stream": stream, "messages": messages,
            **chat_history.options(doc)}
    if stream:
        # L'usage du tour, comme la page le demande (sa jauge de contexte).
        body["stream_options"] = {"include_usage": True}
    if tool_types:
        body["tools"] = [{"type": t} for t in tool_types]
    return body


NO_MODEL = "aucun modèle : le webhook n'en nomme pas, ni [ui].chat_model"


async def _ask(owner: str, hook: dict, model: str, body, kind: str = "webhook",
               progress: Callable[[Live], Awaitable[bool]] | None = None) -> dict:
    """La réponse du modèle (complete), ou {"error"} : pas de modèle, panne.
    `body` : une fonction qui fabrique le corps (elle peut lever, la panne
    est dite pareil) ; `progress` : voir complete."""
    if not model:
        return {"error": NO_MODEL}
    source = stats.SOURCE.set(kind)      # webhook, reminder ou task
    try:
        await _act_as(owner, hook)
        return await complete(owner, hook, await body(), progress)
    except Exception as exc:
        log.exception("%s %s : appel du modèle en échec", kind, hook["id"])
        return {"error": f"panne : {exc}", "status": 0}
    finally:
        stats.SOURCE.reset(source)


async def handle(owner: str, hook: dict, text: str, meta: dict) -> None:
    """Le tour entier d'un message reçu. `meta` : `model` (demandé par le
    corps), `user` (qui l'a écrit, côté Slack), `response_url`,
    `thread_ts` (un sortant JSON seulement). Ne lève pas : une erreur est gardée sur le webhook, dans
    la réponse de la conversation, et envoyée aux sortants."""
    key = (owner, hook["id"])
    lock = _locks.setdefault(key, asyncio.Lock()) if hook["target"] == "conversation" else None
    try:
        if lock is not None:
            async with lock:
                await _turn(owner, hook, text, meta)
        else:
            await _turn(owner, hook, text, meta)
    except Exception as exc:          # dernier filet (la base, un envoi) : rien ne remonte
        log.exception("webhook %s : panne hors du tour", hook["id"])
        await asyncio.to_thread(webhooks.used_in, owner, hook["id"], f"panne : {exc!r}")


def forget(owner: str, wid: str) -> None:
    """Un webhook supprimé : son verrou ne sert plus."""
    _locks.pop((owner, wid), None)


async def _turn(owner: str, hook: dict, text: str, meta: dict) -> None:
    # Relu : une modification ou une suppression depuis la réception compte.
    hook = await asyncio.to_thread(webhooks.get_in, owner, hook["id"])
    if hook is None:
        return
    if not await asyncio.to_thread(still_allowed, owner, hook):
        await asyncio.to_thread(webhooks.used_in, owner, hook["id"],
                                "compte bloqué ou clé retirée : message ignoré")
        return
    if hook["target"] == "none" and not hook.get("reply") and not meta.get("response_url"):
        # Un passe plat dont le sortant a disparu : la réponse n'irait nulle
        # part, le modèle n'est pas appelé.
        await asyncio.to_thread(webhooks.used_in, owner, hook["id"],
                                "passe plat sans webhook sortant : message ignoré")
        return
    errors: list[str] = []
    try:
        reply = await _passthrough(owner, hook, text, meta, errors) if hook["target"] == "none" \
            else _reply(await _in_conversation(owner, hook, text, meta, errors))
    except Exception as exc:          # la question n'a pas pu être rangée
        log.exception("webhook %s : tour en échec", hook["id"])
        errors.append(f"panne : {exc}")
        reply = f"Erreur : {exc}"
    errors += await _deliver(owner, hook, meta, reply)
    await asyncio.to_thread(webhooks.used_in, owner, hook["id"], " ; ".join(errors))


async def _conversation(owner: str, hook: dict) -> tuple[str, dict | None, bool]:
    """(identifiant, document ou None, dédiée à créer) : une nouvelle à
    chaque message ; ou toujours la même — supprimée (ou jamais créée), une
    nouvelle, dédiée, que le webhook gardera."""
    if hook["target"] == "conversation" and hook["conversation"]:
        doc = await asyncio.to_thread(conversations.get, owner, hook["conversation"])
        if doc is not None:
            return hook["conversation"], doc, False
    return _uid(), None, hook["target"] == "conversation"


def _reply(answer: dict) -> str:
    """Le texte d'une réponse rangée, pour un sortant."""
    return answer["content"] if not answer["error"] else f"Erreur : {answer['error']}"


async def _in_conversation(owner: str, hook: dict, text: str, meta: dict,
                           errors: list[str], origin: Origin = WEBHOOK) -> dict:
    """La question et une réponse « en cours » rangées, le modèle appelé, la
    réponse rangée à la place de celle « en cours » → elle, avec `status`
    (celui d'un échec) et `cut`. Annulé (une tâche arrêtée), la réponse
    « en cours » est rangée en erreur avant de laisser passer
    l'annulation."""
    if origin.history:            # la conversation donnée : _append la veut existante
        cid, doc, dedicated = hook["conversation"], None, False
    else:
        cid, doc, dedicated = await _conversation(owner, hook)
    model = _pick_model(hook, meta.get("model") or "", doc)
    question = {"id": _uid(), "role": "user", "content": text, "attachments": [],
                origin.kind: {"id": hook["id"], "name": hook["name"],
                              "from": meta.get("user") or "", "at": _now(), **origin.mark}}
    started = _now()
    # La page affiche `serverTurn` comme une réponse en cours, menée par le
    # proxy ; _settle la remplace, quoi qu'il arrive ensuite.
    pending = {"id": _uid(), "role": "assistant", "content": "", "reasoning": "",
               "tools": [], "sources": [], "model": model, "usage": None, "error": "",
               "started": started, "duration": 0, "serverTurn": True,
               origin.kind: {"id": hook["id"], "name": hook["name"]}}
    def stopped() -> dict:
        out = {**pending, "error": STOPPED, "duration": max(0.001, (_now() - started) / 1000)}
        del out["serverTurn"]
        return out

    write = asyncio.ensure_future(asyncio.to_thread(
        _append, owner, cid,
        None if origin.history else lambda: new_doc(hook, cid, text, model, origin.kind),
        [question, pending]))
    try:
        doc = await asyncio.shield(write)
    except asyncio.CancelledError:
        # L'écriture va au bout dans son fil : la réponse « en cours » qu'elle
        # range est aussitôt remplacée.
        try:
            await write
        except conversations.HistoryError:
            raise asyncio.CancelledError from None     # rien d'écrit, rien à ranger
        await _to_the_end(_settle(owner, cid, question["id"], stopped(), []))
        raise

    inherited = doc if origin.inherit else {}

    async def body():
        if origin.history:
            # Tout jusqu'à la question comprise (la réponse « en cours » non).
            msgs = await asyncio.to_thread(chat_history.messages, owner, doc,
                                           len(doc["messages"]) - 1, await _sees_images(model))
        else:
            msgs = _messages(hook, inherited, origin.frame(text))
        own = hook.get("tools")
        # Dans une conversation donnée, `tools` None : les siens ; [] : aucun.
        wanted = own if origin.history and own is not None else \
            own or inherited.get("tools") or []
        return _body(inherited, model, msgs,
                     list(dict.fromkeys(declarable(wanted) + list(origin.tools))),
                     stream=origin.history)

    async def progress(live: Live) -> bool:
        """L'avancement rangé dans la réponse « en cours » → vrai s'il
        l'est : rien de bloquant pour le tour (une révision concurrente :
        le suivant)."""
        try:
            return await asyncio.to_thread(_show, owner, cid, {**pending, **live.shown()})
        except Exception as exc:          # la base : le tour continue, sa fin sera rangée
            log.warning("%s %s : avancement non rangé (%s)", origin.kind, hook["id"], exc)
            return False

    try:
        if dedicated:
            await asyncio.to_thread(origin.keep, owner, hook["id"], cid)
        got = await _ask(owner, hook, model, body, origin.kind,
                         progress if origin.history else None)
    except asyncio.CancelledError:
        await _to_the_end(_settle(owner, cid, question["id"], stopped(), []))
        raise
    except Exception as exc:                  # la base : la réponse en cours sera l'erreur
        log.exception("%s %s : conversation dédiée non retenue", origin.kind, hook["id"])
        got = {"error": f"panne : {exc}", "status": 0}
    whole = origin.history and got.get("whole")
    answer = {**pending, "content": (whole or got.get("content")) or "",
              "reasoning": got.get("reasoning") or "", "sources": got.get("sources") or [],
              "tools": got.get("tools") or [], **({"cuts": got["cuts"]} if got.get("cuts") else {}),
              "usage": got.get("usage"), "error": got.get("error") or "",
              # En secondes, comme la page (une durée nulle se lirait « en cours »).
              "duration": max(0.001, (_now() - started) / 1000),
              **({"cut": got["cut"]} if got.get("cut") else {})}
    del answer["serverTurn"]
    if answer["error"]:
        errors.append(answer["error"])
    # Rangée même si le tour est annulé maintenant (une tâche arrêtée).
    await _to_the_end(_settle(owner, cid, question["id"], answer, errors))
    return {**answer, "status": got.get("status"), "question": question["id"]}


async def _to_the_end(aw) -> None:
    """`aw` mené à son terme même si l'appelant est annulé pendant ; son
    annulation passe ensuite."""
    job = asyncio.ensure_future(aw)
    try:
        await asyncio.shield(job)
    except asyncio.CancelledError:
        await job
        raise


async def _settle(owner: str, cid: str, question: str, answer: dict, errors: list[str]) -> None:
    """La réponse rangée à la place de celle « en cours ». Si elle ne peut pas
    l'être (trop grande, historique plein, conflits sans fin), une réponse
    courte en erreur la remplace : jamais de « en cours » laissé en base."""
    try:
        if not await asyncio.to_thread(_replace, owner, cid, question, answer):
            errors.append("conversation supprimée, ou question retirée, pendant la réponse")
        return
    except conversations.HistoryError as exc:
        errors.append(f"réponse non rangée : {exc}")
        short = {**answer, "content": "", "reasoning": "", "sources": [], "usage": None,
                 "tools": [], "error": f"réponse non rangée : {exc}"}
        short.pop("cuts", None)
    try:
        await asyncio.to_thread(_replace, owner, cid, question, short)
    except conversations.HistoryError:
        log.warning("tour du proxy : réponse en cours de %s non remplacée", cid)


@asynccontextmanager
async def _conversation_lock(owner: str, cid: str):
    """Un tour du proxy à la fois dans une conversation donnée (deux rappels
    à la même minute) ; le verrou part avec son dernier utilisateur."""
    entry = _conv_locks.setdefault((owner, cid), [asyncio.Lock(), 0])
    entry[1] += 1
    try:
        async with entry[0]:
            yield
    finally:
        entry[1] -= 1
        if not entry[1]:
            _conv_locks.pop((owner, cid), None)


def _streaming(doc: dict | None) -> bool:
    """La conversation finit-elle une réponse que le NAVIGATEUR écrit (pas
    finie, pas menée par le proxy, commencée il y a moins de STREAM_WAIT) ?
    Écrire pendant ce flux mettrait la page en conflit à sa fin."""
    tail = ((doc or {}).get("messages") or [{}])[-1]
    if not isinstance(tail, dict) or not isinstance(tail.get("started"), (int, float)):
        return False
    return tail.get("role") == "assistant" and bool(tail.get("started")) \
        and not tail.get("duration") and not tail.get("error") and not tail.get("serverTurn") \
        and _now() - tail["started"] < STREAM_WAIT * 1000


async def _quiet(owner: str, cid: str) -> None:
    """Attend la fin d'une réponse que le navigateur écrit dans `cid`, au
    plus STREAM_WAIT secondes."""
    for _ in range(int(STREAM_WAIT / STREAM_POLL)):
        if not _streaming(await asyncio.to_thread(conversations.get, owner, cid)):
            return
        await asyncio.sleep(STREAM_POLL)


async def converse(owner: str, source: dict, text: str, origin, errors: list[str], *,
                   slot=None) -> dict:
    """Un tour du proxy dans la conversation `source["conversation"]` du
    compte, qui doit EXISTER (HistoryError 404 sinon), avec son historique
    et ses réglages (Origin.history) : un tour du proxy à la fois, après
    la réponse que le navigateur y écrit peut-être. `slot` (un sémaphore)
    n'est tenu que pendant le tour, pas pendant l'attente. `origin` : un
    Origin, ou une fonction qui le rend APRÈS les attentes (une marque qui
    dit l'heure du tour ; elle peut lever pour ne pas le mener). → la
    réponse rangée (_in_conversation), avec l'id de sa question
    (`question`)."""
    cid = source["conversation"]
    async with _conversation_lock(owner, cid):
        await _quiet(owner, cid)
        async with slot or contextlib.nullcontext():
            o = origin() if callable(origin) else origin
            return await _in_conversation(owner, source, text, {}, errors,
                                          o._replace(history=True, inherit=True))


def retract(owner: str, cid: str, ids: set[str]) -> None:
    """Retire de la conversation les messages `ids` (un tour en erreur que
    l'on redonne), sur sa dernière révision. BLOQUANT."""
    for _ in range(SAVE_TRIES):
        doc = conversations.get(owner, cid)
        if doc is None:
            return
        base = doc.pop("rev", 0)
        doc["messages"] = [m for m in doc.get("messages") or []
                           if not (isinstance(m, dict) and m.get("id") in ids)]
        doc["updated"] = _now()
        try:
            conversations.save(owner, cid, doc, base)
            return
        except conversations.Conflict:
            continue
    raise conversations.HistoryError("conversation modifiée sans cesse ailleurs", 409)


async def scheduled(owner: str, source: dict, text: str, origin: Origin, *,
                    into: str = "", slot=None) -> list[str]:
    """Le tour d'une tâche programmée (un rappel), puis la réponse envoyée
    à son sortant (`reply`) → les erreurs, [] si tout est passé. `into` :
    dans cette conversation du compte, avec son historique et ses réglages
    (Origin.history), un tour du proxy à la fois, après la réponse que le
    navigateur y écrit peut-être ; si elle n'existe pas (ou plus), comme
    sans `into` : dans la conversation dédiée `source["conversation"]`
    (recréée si supprimée), sans l'historique. `slot` (un sémaphore) n'est
    tenu que pendant le tour, pas pendant l'attente. `source` a les champs
    d'un entrant (model, tools, account, api_key_id…). Ne lève pas."""
    errors: list[str] = []
    source = {**source, "target": "conversation", "system": "", "model_override": False}
    try:
        reply = None
        if into:
            try:
                reply = _reply(await converse(owner, {**source, "conversation": into}, text,
                                              origin, errors, slot=slot))
            except conversations.HistoryError as exc:
                if exc.status != 404:     # 404 : supprimée, la dédiée prend le relais
                    raise
        if reply is None:
            async with slot or contextlib.nullcontext():
                reply = _reply(await _in_conversation(owner, source, text, {}, errors, origin))
    except Exception as exc:          # la question n'a pas pu être rangée
        log.exception("%s %s : tour en échec", origin.kind, source["id"])
        errors.append(f"panne : {exc}")
        reply = f"Erreur : {exc}"
    try:
        errors += await _deliver(owner, source, {}, reply)
    except Exception as exc:
        errors.append(f"envoi : {exc}")
    return errors


async def _passthrough(owner: str, hook: dict, text: str, meta: dict,
                       errors: list[str]) -> str:
    """Le PASSE PLAT : rien n'est rangé. Le modèle reçoit le seul message
    (et le prompt système du webhook), sa réponse ne va qu'aux sortants. Le
    tour est INCOGNITO (settings.INCOGNITO) : rien de lui ne survit à la
    réponse — ni échange d'outils gardé, ni cache, ni dépôt dans un bac
    (tools/repository.py : un bac d'un seul appel)."""
    model = _pick_model(hook, meta.get("model") or "", None)

    async def body():
        return _body({}, model, _messages(hook, None, text), declarable(hook.get("tools") or []))

    token = INCOGNITO.set(True)
    try:
        got = await _ask(owner, hook, model, body)
    finally:
        INCOGNITO.reset(token)
    if got.get("error"):
        errors.append(got["error"])
        return f"Erreur : {got['error']}"
    return got.get("content") or ""


async def _deliver(owner: str, hook: dict, meta: dict, reply: str) -> list[str]:
    """La réponse envoyée au sortant de l'entrant et au `response_url` du
    message → les erreurs d'envoi."""
    errors = []
    if hook.get("reply"):
        out = await asyncio.to_thread(webhooks.get_out, owner, hook["reply"])
        if out is None:
            errors.append("webhook sortant de réponse introuvable")
        else:
            extra = {"thread_ts": meta["thread_ts"]} if meta.get("thread_ts") else None
            if (failed := await slack.post(owner, out, reply, extra)):
                errors.append(f"envoi à « {out['name']} » : {failed}")
    if meta.get("response_url"):
        try:
            # Une URL donnée par l'appelant, pas par le compte : jamais une
            # adresse privée, quel que soit [webhooks].allow_private.
            await slack.send(meta["response_url"], reply, {"response_type": "in_channel"},
                             allow_private=False)
        except ToolError as exc:
            errors.append(f"response_url : {exc.message}")
    return errors
