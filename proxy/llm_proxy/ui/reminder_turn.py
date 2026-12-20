"""
Le DÉCLENCHEMENT des rappels (storage/reminders.py, l'outil `reminder`) :
une boucle lancée au démarrage (startup.py) relit les rappels arrivés à
échéance, au plus tard toutes les PERIOD secondes, et mène le tour de
chacun comme celui d'un webhook entrant (webhook_turn.scheduled) : dans la
conversation de la page où il a été créé, avec tout son historique
(chat_history) — ou, faute d'elle (`conversation: "new"`, créé par l'API,
supprimée depuis), dans sa conversation dédiée, avec sa seule consigne ;
sa réponse va aussi à son sortant.

À chaque déclenchement, au nom de qui l'a créé, sont revérifiés : le
compte actif ou la clé du TOML encore là, la clé du compte non révoquée,
et le plafond de déclenchements par jour du compte. Les droits d'outils
sont ceux figés à la création, croisés avec ceux d'une clé gérée
aujourd'hui ; ses outils et son sortant aussi (le sortant, s'il est encore
exposé à l'outil `webhook`). Pendant le tour, comme pour tout tour mené
sans navigateur, l'outil `reminder` refuse toute commande
(tools/reminder.py, HEADLESS).

Le proxy est d'un seul processus (startup.single_process) : un rappel ne
part pas deux fois. Réclamé avant d'être mené (reminders.due), un rappel
interrompu par un arrêt ne repart pas ; une occurrence passée pendant
l'arrêt part au redémarrage si elle a moins de [tools.reminder]
.grace_minutes de retard, sinon elle est notée manquée.
"""

import asyncio
import time

from .. import prompts
from ..access import accounts
from ..access.auth import auth_required, toml_digests
from ..core import config
from ..core.settings import log
from ..storage import reminders, webhooks
from ..tools import mcp, reminder as tool
from . import webhook_turn

MAX_PER_DAY = config.integer("tools.reminder.max_runs_per_day", 48, 1)
PERIOD = 60.0                 # s : relecture au plus tard
PARALLEL = 4                  # tours de rappels menés en même temps, au plus
_tasks: set[asyncio.Task] = set()
_running: set[tuple[str, str]] = set()       # (owner, id) des passages en cours
_slots = asyncio.Semaphore(PARALLEL)


def now() -> float:
    return time.time()


def _origin(r: dict) -> webhook_turn.Origin:
    """Le passage : la consigne seule, sans rien de la conversation (une
    conversation dédiée) ; webhook_turn.scheduled en fait le passage avec
    l'historique dans la conversation d'origine. La marque de la question
    garde l'heure : la page rejoue le message tel que le modèle l'a reçu
    (messages.reminder, api.js comme chat_history)."""
    when = tool.local_time(now(), r["tz"])
    return webhook_turn.Origin(
        "reminder", reminders.set_conversation,
        lambda text: prompts.text("messages.reminder", name=r["name"], when=when, prompt=text),
        inherit=False, mark={"when": when})


def rights(r: dict) -> tuple[str, frozenset | None]:
    """(refus, droits d'outils du tour) : le refus est «» si le créateur
    peut encore dépenser. BLOQUANT."""
    if not auth_required():
        return "proxy ouvert : un tour mené par le proxy exige des comptes ou des clés", None
    if not webhook_turn.still_allowed(r["owner"], r):
        return "compte bloqué ou clé retirée", None
    current = None
    # Une clé GÉRÉE (accounts) : encore là, et ses droits d'aujourd'hui. Une
    # clé du TOML rattachée au compte n'a pas de droits propres : son compte
    # actif suffit (still_allowed).
    if r["account"] is not None and r["api_key_id"] != r["owner"] \
            and r["api_key_id"] not in toml_digests():
        hit = accounts.resolve(r["api_key_id"])
        if hit is None:
            return "clé révoquée", None
        current = hit["tools"]
    frozen = None if r["rights"] is None else frozenset(r["rights"])
    if frozen is None or current is None:
        return "", frozen if current is None else current
    return "", meet(frozen, current)


def meet(a: frozenset, b: frozenset) -> frozenset:
    """Ce que permettent À LA FOIS deux droits d'outils. `mcp` (tous les
    serveurs) couvre `mcp:<serveur>` (tools.granted)."""
    def within(k: str, other: frozenset) -> bool:
        return k in other or (k.startswith(mcp.KIND + ":") and mcp.KIND in other)
    return frozenset(k for k in a if within(k, b)) | frozenset(k for k in b if within(k, a))


async def fire(r: dict, on_time: bool) -> None:
    """Le tour d'un rappel réclamé. Ne lève pas."""
    owner = r["owner"]
    try:
        error, granted = await asyncio.to_thread(rights, r) if on_time else \
            ("occurrence manquée : le proxy était arrêté à l'heure prévue", None)
        if not error and not await asyncio.to_thread(reminders.reserve, owner, now(),
                                                     MAX_PER_DAY):
            error = f"plafond de {MAX_PER_DAY} déclenchements par 24 h atteint"
        if error:
            await asyncio.to_thread(reminders.done, owner, r, error, now(), False)
            return
        errors = []
        if r["reply"] and not await asyncio.to_thread(_exposed, owner, r["reply"], granted):
            errors.append("webhook sortant supprimé, retiré de l'outil, ou outil `webhook` "
                          "plus permis : réponse non envoyée")
            r = {**r, "reply": ""}
        # Dans CETTE tâche seulement (son contexte est le sien).
        accounts.GRANTED.set(granted)
        # Sa conversation d'origine si elle existe SOUS CE COMPTE, sinon la sienne.
        errors += await webhook_turn.scheduled(owner, r, r["prompt"], _origin(r),
                                               into=r["origin"], slot=_slots)
        await asyncio.to_thread(reminders.done, owner, r, " ; ".join(errors), now())
    except Exception:                 # dernier filet : la boucle continue
        log.exception("rappel %s : panne", r["id"])


def _exposed(owner: str, hid: str, granted: frozenset | None) -> bool:
    if not tool.replies(granted):
        return False
    out = webhooks.get_out(owner, hid)
    return out is not None and out["tool"]


async def _guarded(r: dict, on_time: bool) -> None:
    """Un passage à la fois par rappel : une occurrence qui arrive pendant
    la précédente (un tour long) est notée en échec, sans appel."""
    key = (r["owner"], r["id"])
    if key in _running:
        await asyncio.to_thread(reminders.done, r["owner"], r,
                                "passage précédent encore en cours", now(), False)
        return
    _running.add(key)
    try:
        await fire(r, on_time)
    finally:
        _running.discard(key)


async def tick() -> list[asyncio.Task]:
    """Les rappels arrivés à échéance, réclamés et lancés → leurs tâches."""
    started = []
    for r, on_time in await asyncio.to_thread(reminders.due, now()):
        task = asyncio.create_task(_guarded(r, on_time))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        started.append(task)
    return started


def stop() -> None:
    """L'arrêt (startup.py) : les tours en cours abandonnés. Réclamés, ils
    ne repartent pas au redémarrage ; leur réponse « en cours » se lit
    interrompue dans la page."""
    for task in list(_tasks):
        task.cancel()


async def loop() -> None:
    """Jusqu'à l'arrêt (startup.py l'annule, puis appelle stop)."""
    while True:
        try:
            await tick()
            nxt = await asyncio.to_thread(reminders.soonest)
        except Exception:
            log.exception("rappels : relecture en échec")
            nxt = None
        await asyncio.sleep(PERIOD if nxt is None else min(PERIOD, max(1.0, nxt - now())))
