"""
Les serveurs de la configuration, ensemble : leur chargement, leur
démarrage et leur arrêt avec le proxy, leur réconciliation après un
rechargement de [tools.mcp] (core/reload.py), et ce que le reste du proxy
en lit (types de déclaration, état).
"""

import asyncio

from ...core import config, reload
from ...core.settings import log

from . import personal
from .protocol import KIND, STARTUP_WAIT, function_name
from .server import Server


def load(table) -> list[Server]:
    """[tools.mcp] → les serveurs : chaque sous-table en est un, sous son
    nom ; les valeurs simples de la table sont les réglages communs."""
    if not isinstance(table, dict):
        return []
    common = {k: v for k, v in table.items() if not isinstance(v, dict)}
    return [Server(name, t, common=common) for name, t in table.items()
            if isinstance(t, dict)]


# Relu à chaud (core/reload.py) : une NOUVELLE liste de nouveaux serveurs,
# que reconcile() accorde ensuite à ceux qui tournent.
SERVERS: list[Server] = load(config.get("tools.mcp", {}))


_TASKS: dict[str, asyncio.Task] = {}


_RUNNING: dict[str, Server] = {}


_RECONCILING = asyncio.Lock()


def _launch(server: Server, transport=None) -> None:
    if server.missing:
        log.warning("MCP %s : en-tête(s) %s sans valeur (variable "
                    "d'environnement absente ?) — non envoyé(s)",
                    server.name, ", ".join(server.missing))
    server.open(transport)
    _RUNNING[server.name] = server
    _TASKS[server.name] = asyncio.create_task(server.watch(),
                                              name=f"mcp-{server.name}")


def _keep(server: Server, transport=None) -> None:
    """Un serveur de la configuration pris en charge : lancé s'il est
    actif, gardé tel quel sinon (un rechargement le retrouve)."""
    if server.enabled:
        _launch(server, transport)
    else:
        _RUNNING[server.name] = server


async def _halt(name: str) -> Server | None:
    """Arrête la veille d'un serveur qui tourne ; ses liens restent."""
    task = _TASKS.pop(name, None)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return _RUNNING.pop(name, None)


async def start(servers=None, transport=None) -> None:
    """À appeler au DÉMARRAGE de l'application, avant qu'elle n'annonce
    ses outils. Ouvre les serveurs actifs, lance leur découverte et
    l'attend STARTUP_WAIT secondes au plus : passé ce délai, ou pour un
    serveur éteint, le proxy démarre sans ses outils, qui s'enregistrent
    quand il répond. Ne lève pas pour un serveur injoignable."""
    await stop()
    for server in SERVERS if servers is None else servers:
        _keep(server, transport)
    # Les serveurs personnels : leur veille, sans l'attendre.
    personal.start(s.name for s in SERVERS)
    started = [s for s in _RUNNING.values() if s.enabled]
    if not started:
        return
    try:
        await asyncio.wait_for(asyncio.gather(
            *(s.first.wait() for s in started)), STARTUP_WAIT)
    except asyncio.TimeoutError:
        log.warning("MCP : %s sans réponse après %d s — le proxy démarre, "
                    "leurs outils viendront",
                    ", ".join(s.name for s in started if not s.first.is_set()),
                    int(STARTUP_WAIT))


async def stop() -> None:
    """À appeler à l'ARRÊT de l'application : arrête les découvertes,
    ferme les liens. Les outils restent au registre, désactivés."""
    await personal.stop()
    for name in list(_TASKS):
        server = await _halt(name)
        if server is not None:
            await server.close()
    for server in list(_RUNNING.values()):
        await server.close()
    _RUNNING.clear()


async def reconcile() -> None:
    """Après un rechargement de [tools.mcp] : SERVERS (relu) contre ceux
    qui tournent. Un serveur aux mêmes réglages continue (l'objet qui
    tourne reprend sa place dans SERVERS) ; un serveur modifié est
    remplacé — le nouveau reprend ses outils (mêmes noms, même place au
    registre), l'ancien finit ses appels en cours ; un serveur retiré ou
    éteint s'arrête, ses outils désactivés ; un nouveau démarre, sans
    attente."""
    async with _RECONCILING:
        wanted = {s.name: s for s in SERVERS}
        for i, server in enumerate(SERVERS):
            old = _RUNNING.get(server.name)
            if old is not None and old.settings == server.settings:
                old.account_help = server.account_help    # un texte, sans effet
                SERVERS[i] = old
                continue
            if old is not None:
                await _halt(old.name)
                transport = old.transport
                # Ses outils passent au nouveau, sauf ceux dont le nom de
                # fonction change (un autre `prefix`) : ils restent à
                # l'ancien, éteints, repris un jour par ce nom.
                kept = {r: t for r, t in old.tools.items()
                        if t.name == function_name(server.prefix, r)}
                server.tools = kept
                old.tools = {r: t for r, t in old.tools.items() if r not in kept}
                for tool in kept.values():
                    tool.adopt(server, tool.remote)
                old.removed = True
                await old.close()
                log.info("MCP %s : réglages changés, serveur relancé", server.name)
            else:
                transport = server.transport
                log.info("MCP %s : ajouté", server.name)
            _keep(server, transport)
        for name in [n for n in _RUNNING if n not in wanted]:
            old = await _halt(name)
            old.removed = True
            await old.close()
            log.info("MCP %s : retiré de la configuration", name)
    # Un nom partagé ajouté ou retiré, des réglages communs changés : les
    # serveurs personnels suivent.
    await personal.reconcile(s.name for s in SERVERS)


reload.after("tools.mcp", reconcile)


def find(name: str, owner: str | None = None) -> Server | None:
    """Le serveur de la configuration de ce nom ; sinon, si `owner` est
    donné, le serveur personnel de ce compte de ce nom."""
    found = next((s for s in SERVERS if s.name == name), None)
    return found if found is not None or owner is None else personal.find(owner, name)


def accounts() -> list[Server]:
    """Les serveurs à jeton par compte de la configuration."""
    return [s for s in SERVERS if s.per_account]


async def forget_owner(owner: str) -> None:
    """Un compte bloqué : plus aucun de ses liens ni de ses listes, ses
    serveurs personnels fermés."""
    for server in accounts():
        await server.forget(owner)
    await personal.forget(owner)


def configured(tool) -> bool:
    """L'outil vient-il d'un serveur que la configuration n'a pas
    retiré ? (Le registre garde les outils d'un serveur retiré.)"""
    return not tool.server.removed


def kinds() -> frozenset:
    """Les types de déclaration des serveurs de la CONFIGURATION, qu'ils
    aient répondu ou non : `mcp`, et `mcp:<serveur>` pour chacun. Un
    client qui déclare `{"type": "mcp"}` alors qu'aucun serveur n'a encore
    été joint reçoit ainsi le refus du proxy, qui dit pourquoi, et non
    celui d'un backend à qui ce type ne dit rien."""
    if not SERVERS:
        return frozenset()
    return frozenset({KIND, *(f"{KIND}:{s.name}" for s in SERVERS)})


def status() -> list[dict]:
    """L'état des serveurs, pour un tableau de bord ou /healthz : jamais
    les en-têtes, ni la requête de l'URL ; pour un serveur à jeton par
    compte, ni ses outils (ils sont ceux de chaque compte) ni ses
    comptes, seulement leur nombre."""
    out = []
    for s in SERVERS:
        entry = {"name": s.name, "url": s.where, "enabled": s.enabled,
                 "up": s.up, "error": s.error,
                 "protocol": s.version if s.era else None, "era": s.era,
                 "tools": [] if s.per_account else [t.name for t in s.live()]}
        if s.per_account:
            entry.update(per_account=True, accounts=len(s.holders))
        out.append(entry)
    return out
