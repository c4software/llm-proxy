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
MAX_ROUNDS = config.integer("tasks.max_rounds", 40, 1)
VERIFY = config.integer("tasks.verify_nudges", 1, 0)
RETRIES = config.integer("tasks.retries", 3, 0)
BACKOFF = (10.0, 30.0, 90.0)  # s : avant le 1er, 2e, 3e réessai (puis le dernier)
TURN_GRACE = 300               # s : un tour commencé, au plus au-delà de l'échéance
SHUTDOWN_WAIT = 5.0            # s : à l'arrêt, pour ranger les tours annulés
KIND = "task"
NAME = "Tâche longue"         # la marque de ses messages, dans la page

_slots = asyncio.Semaphore(PARALLEL)
_running: dict[tuple[str, str], asyncio.Task] = {}


def now() -> float:
    return time.time()


async def pause(seconds: float) -> None:
    """L'attente avant un réessai ; les tests la remplacent."""
    await asyncio.sleep(seconds)


def _transient(status) -> bool:
    return status in (0, 408, 429) or (isinstance(status, int) and status >= 500)


def _left(t: dict) -> str:
    return f"{max(0, round((t['deadline'] - now()) / 60))} min"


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
            current = finish_task.Current(deadline=t["deadline"])
            finish_task.CURRENT.set(current)
        if now() >= t["deadline"]:
            return "incomplete", "échéance atteinte", ""
        if t["rounds"] >= MAX_ROUNDS:
            return "incomplete", f"{MAX_ROUNDS} tours atteints ([tasks].max_rounds)", ""
        refusal, granted = await asyncio.to_thread(reminder_turn.rights, {**t, "owner": owner})
        if refusal:
            return "failed", refusal, ""
        accounts.GRANTED.set(granted)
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
    """La tâche entière. Ne lève pas, sauf l'annulation (stop)."""
    try:
        status, error, summary = await _lead(owner, tid)
    except asyncio.CancelledError:
        raise
    except Exception as exc:          # dernier filet : la tâche se clôt
        log.exception("tâche %s : panne", tid)
        status, error, summary = "failed", f"panne : {exc}", ""
    if status:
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


async def stop(owner: str, tid: str, status: str = "stopped", error: str = "") -> bool:
    """Arrête une tâche en cours : son issue posée, son tour annulé (sa
    réponse « en cours » rangée en erreur) → faux si elle ne courait pas."""
    stopped = await asyncio.to_thread(tasks.finish, owner, tid, status, error)
    task = _running.get((owner, tid))
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return stopped


async def stop_in(owner: str, cid: str, error: str) -> None:
    """La tâche en cours dans la conversation `cid`, arrêtée (la
    conversation supprimée)."""
    t = await asyncio.to_thread(tasks.running_in, owner, cid)
    if t is not None:
        await stop(owner, t["id"], "stopped", error)


async def stop_all() -> None:
    """L'arrêt du proxy (startup.py) : les tours annulés, leur réponse « en
    cours » rangée en erreur (SHUTDOWN_WAIT s au plus) ; leurs tâches
    passent « incomplete » au démarrage suivant."""
    running = list(_running.values())
    for task in running:
        task.cancel()
    if running:
        await asyncio.wait(running, timeout=SHUTDOWN_WAIT)
