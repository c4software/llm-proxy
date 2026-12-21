"""
Les TÂCHES LONGUES (storage/tasks.py) menées par le proxy : une suite de
tours dans une conversation de la page, sans navigateur, jusqu'à ce que le
modèle dise la tâche finie (l'outil `finish_task`) ou jusqu'à son
échéance. Chaque tour passe par webhook_turn.converse, comme le passage
d'un rappel : tout l'historique de la conversation, ses réglages, ses
outils (ou ceux figés au lancement), plus `finish_task` et `clock`
(l'échéance et le temps restant), et `code_execution` quand il est réservé
aux tâches ([tools.code_execution].tasks_only) ; la réponse est rangée
entière.

Un tour, au nom de qui a lancé la tâche :
  - revérifiés : la tâche court encore, l'échéance et [tasks].max_rounds,
    le compte ou la clé (reminder_turn.rights : droits figés croisés avec
    ceux d'aujourd'hui ; un proxy ouvert est refusé) ;
  - le message du tour (prompts `messages.task`, `tasks.continue`,
    `tasks.verify`) : la consigne au premier tour, puis « continue » ; la
    première fois que le modèle dit la tâche finie, une relance de
    vérification ([tasks].verify_nudges) avant de l'accepter ;
  - une erreur PASSAGÈRE du backend (429, 5xx, panne) est réessayée
    ([tasks].retries, attente croissante BACKOFF) ; un contexte plein clôt
    la tâche « incomplete », toute autre erreur « failed » ;
  - un tour commencé avant l'échéance va au bout, TURN_GRACE secondes au
    plus au-delà.
Arrêtée (stop : la page, la suppression de la conversation), la tâche
annule son tour : la réponse « en cours » est rangée en erreur.

Le bac de `code_execution` est celui de la CONVERSATION
(code_execution.session_of) : une tâche relancée y retrouve ses fichiers.
Avant le premier tour (_prepare), un bac qui ne vivrait pas jusqu'à
l'échéance (plus TURN_GRACE) est archivé puis remplacé ; un bac absent
reçoit la dernière archive de la conversation. À l'issue de la tâche,
le dossier de travail est archivé (tasks.keep_workspace) : la page le
propose au téléchargement.

Au démarrage (startup.py), les tâches restées en cours passent
« incomplete » (tasks.interrupt_running) : elles ne reprennent pas.
"""

import asyncio
import contextvars
import time

from .. import prompts, tools
from ..access import accounts
from ..core import config
from ..core.settings import log
from ..storage import conversations, tasks
from ..tools import clock, code_execution, finish_task
from . import compaction, reminder_turn, webhook_turn

PARALLEL = config.integer("tasks.parallel", 2, 1)
MAX_ROUNDS = config.integer("tasks.max_rounds", 120, 1)
VERIFY = config.integer("tasks.verify_nudges", 1, 0)
RETRIES = config.integer("tasks.retries", 3, 0)
BACKOFF = (10.0, 30.0, 90.0)  # s : avant le 1er, 2e, 3e réessai (puis le dernier)
TURN_GRACE = 300               # s : un tour commencé, au plus au-delà de l'échéance
SHUTDOWN_WAIT = 5.0            # s : à l'arrêt, pour ranger les tours annulés
STOP_WAIT = 30.0               # s : l'archive d'une tâche arrêtée, attendue par la page
KIND = "task"
NAME = "Tâche longue"         # la marque de ses messages, dans la page

_slots = asyncio.Semaphore(PARALLEL)
_running: dict[tuple[str, str], asyncio.Task] = {}
_archiving: dict[tuple[str, str], set[asyncio.Task]] = {}   # (owner, conversation)


def now() -> float:
    return time.time()


async def pause(seconds: float) -> None:
    """L'attente avant un réessai ; les tests la remplacent."""
    await asyncio.sleep(seconds)


def _transient(status) -> bool:
    return status in (0, 408, 429) or (isinstance(status, int) and status >= 500)


def _left(t: dict) -> str:
    return finish_task.left(t["deadline"] - now())


def _origin(t: dict, step: str) -> webhook_turn.Origin:
    """Le tour, au moment où il part (après les attentes de converse) : la
    marque de sa question garde ce que le modèle en a lu (chat_history la
    rejoue : messages.task). L'échéance passée pendant l'attente : pas de
    tour (TimeoutError)."""
    if now() >= t["deadline"]:
        raise TimeoutError
    # code_execution réservé aux tâches : seulement si la clé y a droit
    # (GRANTED, posé par _lead), sinon la requête serait refusée.
    extra = (finish_task.TOOL, clock.TOOL) \
        + ((code_execution.TOOL,) if code_execution.TASKS_ONLY
           and tools.granted(code_execution.TOOL, accounts.GRANTED.get()) else ())
    present = tuple(tool.name for tool in extra
                    if tool.enabled and tool.name not in (t["tools"] or []))
    return webhook_turn.Origin(
        KIND, lambda *_: None, history=True, tools=present,
        mark={"step": step, "round": t["rounds"] + 1, "left": _left(t)})


def _bac(t: dict, granted) -> bool:
    """La tâche, sous ces droits (reminder_turn.rights), dispose-t-elle de
    code_execution (de quoi avoir un bac) ?"""
    if not (code_execution.ENABLED and code_execution.URL and code_execution.TOKEN
            and tools.granted(code_execution.TOOL, granted)):
        return False
    return code_execution.TASKS_ONLY or code_execution.NAME in (t["tools"] or [])


async def _with_bac(t: dict) -> bool:
    """_bac, sous les droits de la tâche revérifiés aujourd'hui."""
    refusal, granted = await asyncio.to_thread(reminder_turn.rights, t)
    return not refusal and _bac(t, granted)


async def _keep(t: dict) -> bool:
    """Le dossier de travail du bac de la conversation, archivé → vrai s'il
    l'est, ou s'il n'y avait rien à garder (code_execution.pack)."""
    data = await code_execution.pack(t["owner"], code_execution.session_of(t["conversation"]))
    if data:
        await asyncio.to_thread(tasks.keep_workspace, t["owner"], t["conversation"], data)
    return data is not None


async def _keep_quietly(t: dict) -> None:
    """_keep sans lever : l'issue de la tâche est posée, l'archive n'est
    qu'un plus."""
    try:
        await _keep(t)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("tâche %s : archive du dossier de travail", t["id"])


def _archive_later(t: dict) -> asyncio.Task:
    """_keep en arrière-plan, suivi par conversation (_archiving) : une
    tâche relancée l'attend, la conversation supprimée l'annule. Un seul à
    la fois par conversation : le nouveau attend la fin du précédent."""
    key = (t["owner"], t["conversation"])
    before = set(_archiving.get(key, ()))

    async def after() -> None:
        if before:
            await asyncio.gather(*before, return_exceptions=True)
        await _keep_quietly(t)
    job = asyncio.create_task(after())
    jobs = _archiving.setdefault(key, set())
    jobs.add(job)

    def done(_) -> None:
        jobs.discard(job)
        if not jobs and _archiving.get(key) is jobs:
            del _archiving[key]
    job.add_done_callback(done)
    return job


async def _settle(key: tuple[str, str], cancel: bool) -> None:
    """Les archivages en cours de la conversation `key`, attendus jusqu'au
    bout (annulés d'abord si `cancel`)."""
    jobs = set(_archiving.get(key, ()))
    for job in jobs if cancel else ():
        job.cancel()
    if jobs:
        await asyncio.gather(*jobs, return_exceptions=True)


async def _prepare(t: dict) -> None:
    """Avant le premier tour : un bac de la conversation qui couvre la
    tâche jusqu'à l'échéance (tête de module). Ne lève pas : sans
    exécuteur, la tâche part sans."""
    owner, session = t["owner"], code_execution.session_of(t["conversation"])
    await _settle((owner, t["conversation"]), cancel=False)   # tâche arrêtée
    bacs, state = await asyncio.gather(code_execution.sessions(owner),
                                       code_execution.status())
    if bacs is None or not isinstance(state, dict):
        return
    limits = state.get("limits") if isinstance(state.get("limits"), dict) else {}
    life = float(limits.get("lifetime") or 0) - float(limits.get("timeout") or 0)
    need = t["deadline"] - now() + TURN_GRACE
    if life < need:
        log.warning("tâche %s : un bac vit %d min (SANDBOX_LIFETIME), moins que la "
                    "tâche (%d min) : il sera perdu avant l'échéance",
                    t["id"], life // 60, need // 60)
    mine = next((b for b in bacs if b.get("session") == session), None)
    if mine is not None:
        if life - float(mine.get("age") or 0) >= min(need, life):
            return
        if not await _keep(t):                # pas d'archive : le bac reste
            log.warning("tâche %s : bac non archivé, gardé tel quel", t["id"])
            return
        await code_execution.destroy(owner, session)
    data = await asyncio.to_thread(tasks.workspace, owner, t["conversation"])
    if data:
        await code_execution.unpack(owner, session, data)


def _source(t: dict) -> dict:
    return {"id": t["id"], "name": NAME, "model": t["model"],
            "tools": t["tools"], "account": t["account"], "api_key_id": t["api_key_id"],
            "conversation": t["conversation"], "target": "conversation", "system": "",
            "model_override": False}


async def _turn(t: dict, step: str, current: finish_task.Current) -> dict:
    """Un tour → la réponse rangée (webhook_turn.converse)."""
    current.outcome, current.summary = None, ""
    text = t["prompt"] if step == "start" else \
        prompts.text("tasks.verify") if step == "verify" else prompts.text("tasks.continue")
    return await asyncio.wait_for(
        webhook_turn.converse(t["owner"], _source(t), text, lambda: _origin(t, step), [],
                              slot=_slots),
        timeout=max(0.0, t["deadline"] - now()) + TURN_GRACE)


async def _lead(owner: str, tid: str) -> tuple[str, str, str]:
    """Les tours, jusqu'à l'issue → (statut, erreur, résumé)."""
    current = None
    step, failures = "start", 0
    while True:
        t = await asyncio.to_thread(tasks.get, owner, tid)
        if t is None or t["status"] != tasks.RUNNING:
            return "", "", ""                      # arrêtée ailleurs : son issue est posée
        if current is None:
            current = finish_task.Current(
                deadline=t["deadline"], session=code_execution.session_of(t["conversation"]))
            finish_task.CURRENT.set(current)
        if now() >= t["deadline"]:
            return "incomplete", "échéance atteinte", ""
        if t["rounds"] >= MAX_ROUNDS:
            return "incomplete", f"{MAX_ROUNDS} tours atteints ([tasks].max_rounds)", ""
        refusal, granted = await asyncio.to_thread(reminder_turn.rights, {**t, "owner": owner})
        if refusal:
            return "failed", refusal, ""
        accounts.GRANTED.set(granted)
        if step == "start" and t["rounds"] == 0 and _bac(t, granted):
            await _prepare({**t, "owner": owner})
        try:
            answer = await _turn({**t, "owner": owner}, step, current)
        except conversations.HistoryError as exc:
            return "failed", f"conversation : {exc}", ""
        except TimeoutError:
            return "incomplete", "échéance dépassée pendant un tour", ""
        # Une relance de vérification ne compte que reçue (tour sans erreur).
        await asyncio.to_thread(tasks.advance, owner, tid,
                                step == "verify" and not answer["error"])
        if answer["error"]:
            if compaction.too_long(answer["error"]):
                return "incomplete", "contexte du modèle plein", ""
            if not _transient(answer.get("status")) or failures >= RETRIES:
                return "failed", answer["error"], ""
            delay = BACKOFF[min(failures, len(BACKOFF) - 1)]
            if now() + delay >= t["deadline"]:
                return "incomplete", "échéance atteinte", ""
            # Le tour en erreur retiré : le réessai ne suit pas une question
            # restée sans réponse (deux messages `user` de suite).
            try:
                await asyncio.to_thread(webhook_turn.retract, owner, t["conversation"],
                                        {answer["id"], answer["question"]})
            except conversations.HistoryError as exc:
                return "failed", f"conversation : {exc}", ""
            await pause(delay)
            failures += 1
            continue                                # le même tour, redonné
        failures = 0
        if current.outcome == "blocked":
            return "incomplete", "", current.summary
        if current.outcome == "done":
            if t["nudges"] + (step == "verify") < VERIFY:
                step = "verify"
                continue
            return "done", "", current.summary
        step = "continue"


async def _run(owner: str, tid: str) -> None:
    """La tâche entière : ses tours, l'archive de son dossier de travail,
    puis son issue. Ne lève pas, sauf l'annulation (stop)."""
    try:
        status, error, summary = await _lead(owner, tid)
    except asyncio.CancelledError:
        raise
    except Exception as exc:          # dernier filet : la tâche se clôt
        log.exception("tâche %s : panne", tid)
        status, error, summary = "failed", f"panne : {exc}", ""
    if not status:                    # arrêtée ailleurs (stop archive)
        return
    t = await asyncio.to_thread(tasks.get, owner, tid)
    if t is not None and await _with_bac({**t, "owner": owner}):
        # Avant l'issue : la page, qui relit les tâches à leur fin, voit
        # l'archive avec elle.
        await _keep_quietly({**t, "owner": owner})
    await asyncio.to_thread(tasks.finish, owner, tid, status, error, summary)


def start(t: dict) -> asyncio.Task:
    """Lance la tâche créée (tasks.create), dans un contexte NEUF : rien
    de la requête qui l'a créée ne la suit (webhook_turn pose le compte).
    → la tâche asyncio, finie quand la tâche l'est."""
    key = (t["owner"], t["id"])
    task = asyncio.create_task(_run(*key), context=contextvars.Context())
    _running[key] = task
    task.add_done_callback(lambda _: _running.pop(key, None))
    return task


async def stop(owner: str, tid: str, status: str = "stopped", error: str = "",
               keep: bool = True) -> bool:
    """Arrête une tâche en cours : son issue posée, son tour annulé (sa
    réponse « en cours » rangée en erreur), son dossier de travail archivé
    (`keep` ; attendu STOP_WAIT s au plus, puis en arrière-plan) → faux si
    elle ne courait pas."""
    stopped = await asyncio.to_thread(tasks.finish, owner, tid, status, error)
    task = _running.get((owner, tid))
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    t = await asyncio.to_thread(tasks.get, owner, tid) if stopped and keep else None
    if t is not None and await _with_bac({**t, "owner": owner}):
        await asyncio.wait({_archive_later({**t, "owner": owner})}, timeout=STOP_WAIT)
    return stopped


async def forget(owner: str, cid: str) -> None:
    """La conversation `cid` supprimée : sa tâche en cours arrêtée, son
    archivage en cours annulé, l'archive de son dossier de travail oubliée,
    son bac détruit."""
    t = await asyncio.to_thread(tasks.running_in, owner, cid)
    if t is not None:
        await stop(owner, t["id"], "stopped", "conversation supprimée", keep=False)
    await _settle((owner, cid), cancel=True)
    await asyncio.to_thread(tasks.drop_workspace, owner, cid)
    if code_execution.URL and code_execution.TOKEN:
        await code_execution.destroy(owner, code_execution.session_of(cid))


async def stop_all() -> None:
    """L'arrêt du proxy (startup.py) : les tours annulés, leur réponse « en
    cours » rangée en erreur (SHUTDOWN_WAIT s au plus) ; leurs tâches
    passent « incomplete » au démarrage suivant."""
    running = list(_running.values()) + [j for jobs in _archiving.values() for j in jobs]
    for task in running:
        task.cancel()
    if running:
        await asyncio.wait(running, timeout=SHUTDOWN_WAIT)
