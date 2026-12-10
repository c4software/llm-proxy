"""
Les SERVEURS MCP PERSONNELS des comptes ([user_mcp].enabled ; lignes de
storage/mcp_servers.py), en service : un `Server` par ligne, `owner` posé.
Ses outils restent HORS du registre global (tools.REGISTRY) : deux comptes
peuvent avoir chacun leur `docs_search`. tools.enabled() les ajoute pour le
compte de la requête (tools(owner)), et eux seuls.

Une tâche (watch) les tient tous : elle charge les serveurs des comptes
actifs (auth.live_owners), oublie ceux d'un compte bloqué, et redemande la
liste de chacun à son échéance (`refresh` de [tools.mcp], pause croissante
sur échec), ou aussitôt sur un signal du serveur (list_changed, outil
refusé). Une route (ui/mcp_routes.py) qui écrit une ligne appelle sync(),
qui recharge les serveurs du compte et découvre tout de suite ceux qui ont
changé.

Un verrou par compte sérialise ce qui change ses serveurs : routes, veille,
blocage, rechargement de [tools.mcp].
"""

import asyncio
import time

from ...access import auth
from ...core import config
from ...core.settings import log
from ...storage import mcp_servers

from .protocol import MIN_GAP, credential
from .server import PARALLEL, Server

ENABLED = config.flag("user_mcp.enabled", False)

# compte → identifiant de la ligne → son serveur.
PERSONAL: dict[str, dict[str, Server]] = {}
_LOCKS: dict[str, asyncio.Lock] = {}
_WAKE: asyncio.Event | None = None
_TASK: asyncio.Task | None = None
# Les noms des serveurs partagés, sans casse (reconcile).
_SHARED: set[str] = set()


def lock(owner: str) -> asyncio.Lock:
    return _LOCKS.setdefault(owner, asyncio.Lock())


def common() -> dict:
    """Les réglages communs de [tools.mcp] en vigueur (timeout, refresh,
    max_tools, verify_ssl…)."""
    return {k: v for k, v in (config.get("tools.mcp") or {}).items()
            if not isinstance(v, dict)}


def _taken(name: str, me: Server) -> bool:
    """Le nom de fonction `name` est-il pris pour le compte de `me` : un
    outil du proxy (du registre, encore configuré, ou du navigateur), ou
    celui d'un autre de ses serveurs ?"""
    from ... import tools as registry       # à l'usage : pas de cycle

    for t in (*registry.REGISTRY, *registry.PAGE):
        if t.name == name and not getattr(getattr(t, "server", None), "removed", False):
            return True
    return any(name == t.name for s in PERSONAL.get(me.owner, {}).values()
               if s is not me for t in s.tools.values())


def table(row: dict) -> dict:
    """La ligne d'un serveur → sa table, comme celle d'un [tools.mcp.<nom>]."""
    headers = dict(row["extra"])
    if row["header"] and row["key"]:
        headers[row["header"]] = credential(row["header"], row["key"])
    return {"url": row["url"], "headers": headers}


def build(row: dict, transport=None) -> Server:
    """Un serveur personnel (non ouvert) pour cette ligne. SystemExit pour
    une ligne que le magasin aurait dû refuser."""
    server = Server(row["name"], table(row), transport=transport, common=common(),
                    owner=row["owner"], taken=_taken)
    server.row = row["id"]
    server.on_change = wake
    server.disabled = row["disabled"]
    server.blocked = row["name"].casefold() in _SHARED
    return server


def servers(owner: str | None) -> list[Server]:
    return list(PERSONAL.get(owner, {}).values()) if owner is not None else []


def tools(owner: str | None) -> list:
    """Les outils personnels de ce compte en service : vivants, non coupés,
    son serveur ni bloqué ni en conflit."""
    return [t for s in servers(owner) for t in s.live() if s.shows(t.remote, owner)]


def find(owner: str | None, name: str) -> Server | None:
    """Le serveur personnel de ce nom du compte (sans casse)."""
    return next((s for s in servers(owner) if s.name.casefold() == name.casefold()), None)


def kinds(owner: str | None) -> frozenset:
    """Ce que le compte peut déclarer : `mcp`, `mcp:<nom>` de chacun de ses
    serveurs, et le nom de chaque outil connu."""
    mine = servers(owner)
    if not mine:
        return frozenset()
    from .protocol import KIND
    return frozenset({KIND, *(f"{KIND}:{s.name}" for s in mine),
                      *(t.name for s in mine for t in s.tools.values())})


async def _discover(server: Server) -> str:
    """Une découverte d'un serveur personnel, son issue écrite pour la
    page. Rend «» ou l'erreur."""
    if server.blocked:
        error = f"the name {server.name} is taken by a shared MCP server: rename it."
        server.up, server.error, server.next_at = False, error, None
    else:
        ok = await server.refresh()
        server.failures = 0 if ok else server.failures + 1
        pause = server.pause(server.failures)
        server.next_at = None if pause is None else time.monotonic() + pause
        error = "" if ok else server.error
    await asyncio.to_thread(mcp_servers.used, server.owner, server.row, error)
    return error


async def _close(server: Server) -> None:
    await server.close()
    server.tools.clear()


async def sync(owner: str, transport=None) -> None:
    """Les serveurs du compte, relus de la base : un nouveau ou un modifié
    est (re)construit et découvert aussitôt, un retiré fermé (ses appels
    en cours finissent), un inchangé garde son lien — et reçoit ses outils
    coupés du jour."""
    if not ENABLED:
        return
    async with lock(owner):
        # Relues SOUS le verrou : deux écritures du compte se suivent, la
        # seconde ne repose pas un serveur que la première a retiré.
        rows = await asyncio.to_thread(mcp_servers.rows, owner)
        mine = PERSONAL.setdefault(owner, {})
        wanted = {r["id"]: r for r in rows}
        for sid in [s for s in mine if s not in wanted]:
            await _close(mine.pop(sid))
        fresh = []
        for sid, row in wanted.items():
            try:
                server = build(row, transport)
            except SystemExit as exc:
                log.warning("MCP : serveur personnel %s écarté — %s", sid, exc)
                continue
            old = mine.get(sid)
            if old is not None and old.settings == server.settings \
                    and old.name == server.name and old.blocked == server.blocked:
                old.disabled = server.disabled
                continue
            if old is not None:
                await _close(old)
            server.open(transport or (old.transport if old else None))
            mine[sid] = server
            fresh.append(server)
        if not mine:
            PERSONAL.pop(owner, None)
        gate = asyncio.Semaphore(PARALLEL)

        async def one(server):
            async with gate:
                await _discover(server)
        await asyncio.gather(*(one(s) for s in fresh))


async def forget(owner: str) -> None:
    """Un compte bloqué, ou sans plus aucun serveur : ses serveurs fermés."""
    async with lock(owner):
        for server in PERSONAL.pop(owner, {}).values():
            await _close(server)


async def reconcile(shared_names) -> None:
    """Après un rechargement de [tools.mcp] : les noms partagés relus (un
    personnel homonyme est bloqué, un conflit levé le rend), et les
    réglages communs (un serveur dont ils changent est reconstruit)."""
    _SHARED.clear()
    _SHARED.update(n.casefold() for n in shared_names)
    for owner in list(PERSONAL):
        await sync(owner)


def wake() -> None:
    if _WAKE is not None:
        _WAKE.set()


async def _pass() -> float:
    """Un passage : comptes chargés ou oubliés, découvertes échues. Rend
    l'attente avant le suivant (60 s au plus : un compte rétabli ou une
    ligne posée par une autre instance est vu dans la minute)."""
    active = await asyncio.to_thread(auth.live_owners)
    stored = await asyncio.to_thread(mcp_servers.owners)
    for owner in [o for o in PERSONAL if o not in active]:
        await forget(owner)
    # Un compte chargé sans plus de ligne, ou actif et pas chargé : relu
    # (sous son verrou, sync() voit l'état du moment).
    for owner in {o for o in PERSONAL if o not in stored} \
            | {o for o in stored if o in active and o not in PERSONAL}:
        await sync(owner)
    now = time.monotonic()
    due = [s for owner in list(PERSONAL) for s in servers(owner)
           if s.next_at is not None and s.next_at <= now]
    gate = asyncio.Semaphore(PARALLEL)

    async def one(server):
        async with gate, lock(server.owner):
            if PERSONAL.get(server.owner, {}).get(server.row) is server:
                await _discover(server)
    await asyncio.gather(*(one(s) for s in due))
    waits = [s.next_at - time.monotonic() for owner in PERSONAL for s in servers(owner)
             if s.next_at is not None]
    return max(0.0, min([60.0, *waits]))


async def watch() -> None:
    while True:
        started = time.monotonic()
        try:
            wait = await _pass()
        except Exception:               # la tâche ne meurt jamais
            log.exception("MCP : veille des serveurs personnels en échec")
            wait = 60.0
        try:
            await asyncio.wait_for(_WAKE.wait(), wait)
        except asyncio.TimeoutError:
            pass
        _WAKE.clear()
        await asyncio.sleep(max(0.0, started + MIN_GAP - time.monotonic()))


def start(shared_names) -> None:
    """Avec le proxy (registry.start) : la veille, sans l'attendre."""
    global _WAKE, _TASK
    _SHARED.clear()
    _SHARED.update(n.casefold() for n in shared_names)
    if not ENABLED:
        return
    _WAKE = asyncio.Event()
    _TASK = asyncio.create_task(watch(), name="mcp-personal")


async def stop() -> None:
    global _TASK
    if _TASK is not None:
        _TASK.cancel()
        await asyncio.gather(_TASK, return_exceptions=True)
        _TASK = None
    for owner in list(PERSONAL):
        await forget(owner)


def status() -> dict:
    """Pour /healthz : des compteurs seulement (ni noms ni adresses)."""
    mine = [s for owner in PERSONAL for s in servers(owner)]
    return {"enabled": ENABLED, "servers": len(mine),
            "up": sum(1 for s in mine if s.up)}
