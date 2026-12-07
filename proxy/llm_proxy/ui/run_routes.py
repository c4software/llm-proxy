"""
Les COURSES du chat de la page : une réponse de /ui/chat/completions que
le proxy mène jusqu'au bout sans dépendre de la connexion qui l'a
demandée. Une coupure du réseau du poste (Chrome annule toutes ses
requêtes quand une interface change) ne perd plus la réponse : la page
se rebranche et reprend la lecture où elle s'était arrêtée.

  POST /ui/chat/completions          avec `X-Run: <id>` (tiré par la page,
                                     16 à 64 caractères [A-Za-z0-9_-]) et
                                     `X-Message: <id du message écrit>` :
                                     la réponse devient une course ; 409 si
                                     l'identifiant est déjà pris, 429 au-delà
                                     des bornes
  GET  /ui/chat/runs/{id}?after=n    les événements de la course après le
                                     numéro n (-1 : depuis le début), puis la
                                     suite ; `alone=1` : 409 si un autre
                                     lecteur la suit déjà (un autre onglet) ;
                                     410 si les événements demandés ne sont
                                     plus gardés ; 404 inconnue
  POST /ui/chat/runs/{id}/stop       l'arrêt (Stop, Échap) : fermer la
                                     connexion n'arrête plus rien

Le flux de la course est celui de la réponse (relais ou boucle des outils
hébergés), découpé en événements SSE (une ligne vide les sépare) ; chacun
reçoit une ligne `id: <n>`, son numéro, que la page retient. Les
événements sont gardés en mémoire, MAX_BYTES par course (au-delà, les
plus anciens sortent : un rebranchement en deçà reçoit 410).

Une course sans lecteur depuis [ui].stream_detach_timeout secondes est
arrêtée (-1 : jamais) ; arrêtée ou finie, sa consommation est comptée
comme celle d'une réponse ordinaire (relay, hosted_loop). Finie, elle
reste lisible en mémoire KEEP secondes ; si aucun lecteur ne l'a lue
jusqu'au bout, elle est alors rangée (storage/runs.py, hors incognito et
sauf arrêt demandé) : la page la relit en rouvrant la conversation.
Les bornes (MAX_RUNS, MAX_PER_OWNER) portent sur les courses EN COURS.

En mémoire d'UN processus : le proxy n'a qu'un worker (startup.py). Un
redémarrage perd les courses en cours ; la page le sait (404) et retombe
sur sa coupure ordinaire.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from ..access.auth import ui_client
from ..core import config
from ..core.httputil import error_response, json_only
from ..core.settings import CONVERSATION, INCOGNITO
from ..storage import runs
from ..upstream.relaying import CLIENT_CLOSED
from . import dashboard

log = logging.getLogger("albert-proxy")
router = APIRouter()

# Une course sans lecteur est arrêtée au bout de ce délai (s) ; -1 : jamais.
DETACH = config.num("ui.stream_detach_timeout", 600)
# Une course finie reste lisible en mémoire ce délai (s) après sa fin.
KEEP = 120.0
# Courses EN COURS, tous comptes, et par compte.
MAX_RUNS = 64
MAX_PER_OWNER = 8
# Octets d'événements gardés par course.
MAX_BYTES = 32_000_000
# Le balayage (arrêt des courses sans lecteur, oubli des finies), en s.
SWEEP_EVERY = 15.0

HEADER = "x-run"
_ID = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")
_END = re.compile(rb"\r?\n\r?\n")
SSE = {"content-type": "text/event-stream", "cache-control": "no-cache",
       "x-accel-buffering": "no"}

clock = time.monotonic


@dataclass(eq=False)
class Run:
    owner: str
    id: str
    conversation: str             # «» en incognito : rien n'est rangé
    message: str
    events: list = field(default_factory=list)
    first: int = 0                # numéro de events[0]
    size: int = 0
    starting: bool = True         # la réponse n'a pas encore commencé
    done: bool = False
    stopped: bool = False         # arrêt demandé par la page
    delivered: bool = False       # un lecteur l'a lue jusqu'au bout
    readers: int = 0
    alone_since: float = 0.0      # sans lecteur depuis (clock)
    ended: float | None = None
    task: asyncio.Task | None = None
    headers: dict = field(default_factory=lambda: dict(SSE))
    wake: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def next(self) -> int:
        return self.first + len(self.events)

    def append(self, event: bytes) -> None:
        self.events.append(event.rstrip(b"\r\n") + b"\nid: %d\n\n" % self.next)
        self.size += len(self.events[-1])
        while self.size > MAX_BYTES and len(self.events) > 1:
            self.size -= len(self.events.pop(0))
            self.first += 1
        self.notify()

    def notify(self) -> None:
        woken, self.wake = self.wake, asyncio.Event()
        woken.set()

    def finish(self) -> None:
        if not self.done:
            self.done = True
            self.ended = clock()
        self.notify()


# Les courses en mémoire, par (compte, identifiant) : en cours, et finies
# depuis moins de KEEP secondes.
RUNS: dict[tuple[str, str], Run] = {}


def valid(rid) -> bool:
    return isinstance(rid, str) and bool(_ID.match(rid))


def valid_message(message) -> bool:
    return isinstance(message, str) and 0 < len(message) <= 64


def closed():
    if not dashboard.UI_CHAT:
        return error_response("openai", 404, "unknown_route",
                              "chat de la page désactivé ([ui].chat)")
    return None


async def start(request: Request, rid: str, message: str, respond):
    """La réponse `await respond()` (celle de /ui/chat/completions), menée
    en course `rid` du compte. Une réponse qui n'est pas un flux SSE réussi
    (une erreur, du JSON) est rendue telle quelle, sans course."""
    owner = ui_client(request)
    if not valid(rid):
        return error_response("openai", 400, "invalid_request_error",
                              "X-Run : 16 à 64 caractères [A-Za-z0-9_-]")
    kept = await asyncio.to_thread(runs.exists, owner, rid)
    # Rien n'attend entre ce test et l'inscription : deux requêtes au même
    # identifiant ne passent pas toutes les deux.
    if kept or (owner, rid) in RUNS:
        return error_response("openai", 409, "conflict", "course déjà connue")
    live = [o for (o, _), r in RUNS.items() if not r.done]
    if len(live) >= MAX_RUNS or live.count(owner) >= MAX_PER_OWNER:
        return error_response("openai", 429, "rate_limit_exceeded",
                              "trop de réponses en cours ; en arrêter une")
    conversation = "" if INCOGNITO.get() else (CONVERSATION.get() or "")
    run = Run(owner, rid, conversation, message if valid_message(message) else "")
    RUNS[(owner, rid)] = run
    try:
        response = await respond()
    except BaseException:
        _drop(run)
        raise
    if not (isinstance(response, StreamingResponse) and response.status_code == 200
            and "event-stream" in response.headers.get("content-type", "")):
        _drop(run)
        return response
    run.headers = {**SSE, **{k: v for k, v in response.headers.items()
                             if k.lower() != "content-length"}}
    run.starting = False
    run.alone_since = clock()
    run.task = asyncio.create_task(_pump(run, response.body_iterator))
    run.notify()                              # les rebranchements en attente
    if run.stopped:
        # Arrêtée pendant l'attente du backend : la réponse entre dans son
        # générateur, puis est annulée (comptée, backend fermé).
        await asyncio.sleep(0)
        run.task.cancel()
        return Response(status_code=CLIENT_CLOSED)
    return StreamingResponse(_follow(run, -1), status_code=200, headers=run.headers)


def _drop(run: Run) -> None:
    """Une course qui n'a pas eu lieu : oubliée, ses lecteurs relâchés."""
    RUNS.pop((run.owner, run.id), None)
    run.finish()


async def _pump(run: Run, body) -> None:
    """Les octets de la réponse → les événements de la course. Annulée ou
    arrêtée (run.stopped), la réponse l'est avec elle et compte ce qu'elle
    a consommé (relay, hosted_loop : 499)."""
    buf = b""
    try:
        try:
            async for chunk in body:
                buf += chunk if isinstance(chunk, bytes) else str(chunk).encode()
                *events, buf = _END.split(buf)
                for event in events:
                    if event.strip():
                        run.append(event)
                if run.stopped:
                    break
            else:
                if buf.strip():
                    run.append(buf)
        finally:
            closing = getattr(body, "aclose", None)
            if closing is not None:
                await closing()
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("course %s : réponse interrompue", run.id)
    finally:
        run.finish()


async def _follow(run: Run, after: int):
    """Les événements de `run` après le numéro `after`, puis la suite
    jusqu'à sa fin. Un lecteur qui part (client déconnecté) est décompté ;
    un lecteur dépassé par la borne (ses événements sortis du tampon)
    s'arrête là : son rebranchement recevra 410."""
    run.readers += 1
    try:
        at = after + 1
        while True:
            while at < run.next:
                if at < run.first:
                    return
                yield run.events[at - run.first]
                at += 1
            if run.done:
                run.delivered = True
                return
            await run.wake.wait()
    finally:
        run.readers -= 1
        if run.readers == 0:
            run.alone_since = clock()


def _replay(events: list[bytes]):
    async def gen():
        for event in events:
            yield event
    return gen()


@router.get("/ui/chat/runs/{rid}")
async def ui_run(request: Request, rid: str, after: int = -1, alone: int = 0):
    if (off := closed()) is not None:
        return off
    owner = ui_client(request)
    run = RUNS.get((owner, rid)) if valid(rid) else None
    if run is not None and run.starting and not alone:
        # Un POST coupé par le réseau pendant l'attente du backend : le
        # rebranchement attend la réponse, ou son échec (inconnue).
        while run.starting and not run.done:
            await run.wake.wait()
        if RUNS.get((owner, rid)) is not run:
            run = None
    if run is not None:
        if alone and (run.readers or run.starting):
            return error_response("openai", 409, "conflict",
                                  "la réponse est suivie par un autre onglet")
        if after + 1 < run.first:
            return error_response("openai", 410, "gone",
                                  "le début de la réponse n'est plus gardé")
        return StreamingResponse(_follow(run, after), headers=run.headers)
    kept = await asyncio.to_thread(runs.get, owner, rid) if valid(rid) else None
    if kept is None:
        return error_response("openai", 404, "not_found", "course inconnue")
    first, events = kept
    if after + 1 < first:
        return error_response("openai", 410, "gone",
                              "le début de la réponse n'est plus gardé")
    return StreamingResponse(_replay(events[after + 1 - first:]), headers=SSE)


@router.post("/ui/chat/runs/{rid}/stop")
async def ui_run_stop(request: Request, rid: str):
    if (off := closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    run = RUNS.get((ui_client(request), rid)) if valid(rid) else None
    if run is None:
        return error_response("openai", 404, "not_found", "course inconnue")
    stopping = not run.done
    if stopping:
        run.stopped = True
        if run.task is not None:
            run.task.cancel()
    return {"id": rid, "stopped": stopping}


def _keep(run: Run) -> None:
    """Une course finie qui sort de la mémoire : rangée si aucun lecteur ne
    l'a lue jusqu'au bout (hors incognito, sauf arrêt demandé)."""
    if not run.delivered and not run.stopped and run.conversation and run.message:
        runs.keep(run.owner, run.id, run.conversation, run.message,
                  run.first, list(run.events))


async def sweep() -> None:
    """Un passage du balayage : les courses sans lecteur depuis DETACH
    secondes sont arrêtées ; les finies, KEEP secondes après leur fin,
    sortent de la mémoire (rangées s'il le faut) ; les rangées sont
    oubliées après leur garde."""
    now = clock()
    leaving = []
    for key, run in list(RUNS.items()):
        if not run.done:
            if DETACH >= 0 and run.task is not None and run.readers == 0 \
                    and now - run.alone_since > DETACH:
                run.task.cancel()
        elif run.readers == 0 and run.ended is not None and now - run.ended > KEEP:
            leaving.append((key, run))
    for key, run in leaving:
        # Rangée avant de sortir de la mémoire : un rebranchement entre les
        # deux la trouve toujours.
        await asyncio.to_thread(_keep, run)
        RUNS.pop(key, None)
    await asyncio.to_thread(runs.purge)


async def sweep_loop() -> None:
    """Le balayage, toutes les SWEEP_EVERY secondes (une tâche du
    démarrage, startup.py). Une erreur d'un passage n'arrête pas les
    suivants."""
    while True:
        await asyncio.sleep(SWEEP_EVERY)
        try:
            await sweep()
        except Exception:
            log.exception("balayage des courses du chat")


def stop_all() -> None:
    """L'arrêt du proxy : les courses en cours sont arrêtées (comptées,
    backends fermés)."""
    for run in RUNS.values():
        if run.task is not None and not run.done:
            run.task.cancel()
