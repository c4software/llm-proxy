"""
Un SERVEUR MCP : ses réglages, ses liens (link.py), la découverte de ses
outils, leurs appels, et sa veille (rafraîchissement, reprise après
panne).

Trois sortes de serveurs :
  * PARTAGÉ ordinaire ([tools.mcp.<nom>]) : un lien, aux en-têtes de la
    configuration ; une liste d'outils, la même pour tous ;
  * PARTAGÉ à JETON PAR COMPTE (`per_account`) : chaque compte branche son
    jeton (storage/mcp_tokens.py, Configuration → MCP). Un lien par
    compte, une liste d'outils et des définitions PAR COMPTE (`seen`,
    `defs`) : un compte ne voit que ce que le serveur liste pour son
    jeton, et rien de ce qu'il liste pour un autre ;
  * PERSONNEL (`owner` posé : personal.py, storage/mcp_servers.py) : celui
    d'un compte, comme un ordinaire (un lien, une liste), mais servi à ce
    compte seul, et ses outils restent HORS du registre global — deux
    comptes peuvent avoir chacun leur `docs_search`.
"""

import asyncio
import fnmatch
import random
import time
from collections import OrderedDict
from urllib.parse import urlsplit

from ...access import auth
from ...core import config
from ...core.settings import log
from ...storage import mcp_tokens

from .link import Link
from .protocol import (
    MAX_LINKS,
    MAX_TOOLS,
    MIN_GAP,
    REFRESH,
    TIMEOUT,
    TRANSPORT,
    USER_AGENT,
    NAME,
    credential,
    definition,
    header_name,
    Failure,
    function_name,
    _clean,
)
from .tool import McpTool

MAX_HELP = 500
# Comptes découverts en même temps par un passage de la veille : un
# serveur en panne ne la retient pas N × timeout.
PARALLEL = 8


def _setting(table: dict, key: str, default, cast, label: str, name: str):
    value = table.get(key, default)
    try:
        return cast(value)
    except (TypeError, ValueError):
        raise SystemExit(f"{config.CONFIG_PATH} : tools.mcp.{name}.{key} "
                         f"doit être {label} (reçu {value!r})")


def _names(table: dict, key: str, name: str) -> list[str]:
    value = table.get(key, [])
    if isinstance(value, str):
        value = [p.strip() for p in value.split(",")]
    if not isinstance(value, list):
        raise SystemExit(f"{config.CONFIG_PATH} : tools.mcp.{name}.{key} "
                         f"doit être une liste de chaînes")
    return [str(v) for v in value if str(v).strip()]


def _header(key, where: str) -> str:
    """Un nom d'en-tête que la configuration peut poser."""
    try:
        return header_name(key)
    except ValueError as exc:
        raise SystemExit(f"{where} : {exc}") from None


class Server:
    """Un serveur MCP de la configuration : ses réglages, ses liens, et
    les outils qu'il a apportés au registre. `common` : les valeurs simples
    de [tools.mcp], défauts de ses réglages."""

    def __init__(self, name: str, table: dict, transport=None, common=None,
                 owner: str | None = None, taken=None):
        """`owner` : le compte d'un serveur PERSONNEL ; `taken(nom)` : le
        nom de fonction est-il déjà pris pour ce compte (personal.py)."""
        where = f"{config.CONFIG_PATH} : [tools.mcp.{name}]" if owner is None \
            else f"serveur MCP «{name}» du compte"
        if not NAME.fullmatch(name):
            raise SystemExit(f"{where} : nom de serveur invalide (lettres, "
                             f"chiffres, «_», «-» ; 32 caractères au plus)")
        common = common or {}
        table = {**{k: v for k, v in common.items()
                    if k in ("timeout", "refresh", "max_tools")}, **table}
        self.name = name
        self.owner, self.taken = owner, taken
        # Un personnel : les outils que son compte a coupés ; `blocked` : son
        # nom est pris par un serveur partagé (personal.reconcile).
        self.disabled: frozenset = frozenset()
        self.blocked = False
        self.next_at: float | None = 0.0     # personnel : prochaine découverte
        self.failures = 0
        self.row = ""                        # personnel : sa ligne en base
        self.on_change = None                # personnel : réveille sa veille
        self.enabled = bool(table.get("enabled", True))
        self.url = str(table.get("url") or "")
        try:
            parts = urlsplit(self.url)
            valid = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            parts, valid = None, False
        if not valid:
            raise SystemExit(f"{where} : `url` doit être une URL http(s) "
                             f"(reçu {self.url!r})")
        # Pour le journal : sans la requête, qui peut porter une clé.
        self.where = f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}" \
                     f"{parts.path}"
        headers = table.get("headers", {})
        if not isinstance(headers, dict):
            raise SystemExit(f"{where} : `headers` doit être une table")
        self.per_account = bool(table.get("per_account", False))
        self.account_header = _header(table.get("account_header", "Authorization"),
                                      where)
        self.account_help = _clean(table.get("account_help"), MAX_HELP)
        # Un secret ${VAR} dont la variable manque rend «» ou «Bearer » :
        # l'en-tête n'est pas envoyé, et le démarrage le signale.
        self.headers, self.missing = {"User-Agent": USER_AGENT}, []
        for key, value in headers.items():
            key = _header(key, where)
            if self.per_account and key.lower() == self.account_header.lower():
                raise SystemExit(f"{where} : «{key}» porte le jeton de chaque "
                                 f"compte (`account_header`), il ne se "
                                 f"configure pas dans `headers`")
            value = str(value)
            if not value.strip() or value != value.rstrip():
                self.missing.append(key)
            else:
                self.headers[key] = value
        self.prefix = str(table.get("prefix", name)) if owner is None else name
        if self.prefix and not NAME.fullmatch(self.prefix):
            raise SystemExit(f"{where} : `prefix` invalide (lettres, "
                             f"chiffres, «_», «-» ; ou «» pour aucun)")
        # Motifs sur le nom de l'outil CHEZ LE SERVEUR (`get_*`) : `tools`
        # non vide = seuls ceux-là ; `exclude` = jamais ceux-là.
        self.allow = _names(table, "tools", name)
        self.exclude = _names(table, "exclude", name)
        self.timeout = _setting(table, "timeout", TIMEOUT, float,
                                "un nombre", name)
        self.refresh_every = _setting(table, "refresh", REFRESH, float,
                                      "un nombre", name)
        self.max_tools = _setting(table, "max_tools", MAX_TOOLS, int,
                                  "un entier", name)
        self.verify_ssl = bool(table.get("verify_ssl", True))
        self.transport = transport or TRANSPORT
        # Ce qui, s'il change, fait un autre serveur (registry.reconcile).
        self.settings = (self.enabled, self.url, sorted(self.headers.items()),
                         self.missing, self.per_account, self.account_header,
                         self.prefix, self.allow, self.exclude,
                         self.timeout, self.refresh_every, self.max_tools,
                         self.verify_ssl)

        self.removed = False              # retiré de la configuration
        self.tools: dict[str, McpTool] = {}     # par nom chez le serveur
        self.up: bool | None = None       # issue de la dernière découverte
        self.error = ""
        self.shared: Link | None = None   # serveur ordinaire : son lien
        # Serveur à jeton par compte, par compte (son client) :
        self.links: OrderedDict[str, Link] = OrderedDict()
        self.draining: set[Link] = set()  # liens retirés, appels en cours
        self.holders: dict[str, frozenset] = {}   # jeton posé → outils coupés
        self.seen: dict[str, frozenset] = {}      # outils de sa liste
        self.defs: dict[str, dict] = {}           # outil → sa définition
        self.due: dict[str, tuple[float, int]] = {}   # (échéance, échecs)
        self.ok: dict[str, bool] = {}             # issue de sa découverte
        self._locks: dict[str, asyncio.Lock] = {}
        self._said: set = set()
        self._stale = self.first = None

    # ── état du lien ordinaire, lu par /healthz et les tests ─────────────

    @property
    def era(self) -> str | None:
        return self.shared.era if self.shared else None

    @property
    def version(self) -> str | None:
        return self.shared.version if self.shared else None

    @property
    def ttl(self) -> float:
        return self.shared.ttl if self.shared else 0.0

    # ── ouverture, fermeture ────────────────────────────────────────────

    def open(self, transport=None) -> None:
        """Prépare le serveur. Dans la boucle asyncio qui servira : les
        verrous lui sont liés."""
        if transport is not None:
            self.transport = transport
        self._stale, self.first = asyncio.Event(), asyncio.Event()
        self._locks.clear()
        if not self.per_account:
            self.shared = Link(self, self.headers, self.owner)
            self.shared.open()

    async def close(self) -> None:
        """Retire tous ses liens, en parallèle : un lien libre est fermé,
        un lien en cours d'appel l'est à la fin de l'appel (un serveur
        modifié ou retiré à chaud) ; ses outils ne sont plus servis."""
        links = [*([self.shared] if self.shared else []),
                 *self.links.values(), *self.draining]
        self.links.clear()
        self.draining.clear()
        await asyncio.gather(*(self._retire(link) for link in links))
        self.seen.clear()
        self.defs.clear()
        for tool in self.tools.values():
            tool.live = False

    def changed(self, owner: str | None = None) -> None:
        """La liste a peut-être changé (celle d'un compte, s'il est
        nommé) : avance la prochaine découverte."""
        if owner is not None and owner in self.due:
            self.due[owner] = (0.0, self.due[owner][1])
        self.next_at = 0.0
        if self.on_change is not None:
            self.on_change()
        if self._stale is not None:
            self._stale.set()

    def say(self, key, message: str, *args) -> None:
        """Un avertissement, UNE fois : la découverte repasse à chaque
        période sur les mêmes outils écartés."""
        if key not in self._said:
            self._said.add(key)
            log.warning(message, *args)

    # ── les outils ──────────────────────────────────────────────────────

    def _wanted(self, remote: str) -> bool:
        match = fnmatch.fnmatchcase
        return (not self.allow or any(match(remote, p) for p in self.allow)) \
            and not any(match(remote, p) for p in self.exclude)

    def _tool(self, remote: str) -> McpTool | None:
        """L'outil du registre pour cet outil distant : le sien, ou un
        outil MCP INACTIF qui porte déjà ce nom de fonction (un serveur
        modifié, retiré puis remis) — repris, puisque le registre ne sait
        pas retirer ; sinon un nouveau. None : le nom est pris."""
        from ... import tools as registry  # à l'usage : pas de cycle

        tool = self.tools.get(remote)
        if tool is not None:
            return tool
        name = function_name(self.prefix, remote)
        if self.owner is not None:
            # Personnel : hors du registre ; un nom pris (un outil du proxy,
            # un autre de ses serveurs) l'écarte.
            if self.taken is not None and self.taken(name, self):
                self.say(("name", remote), "MCP %s : outil %r écarté — le nom "
                         "de fonction %s est déjà pris", self.name, remote[:80], name)
                return None
            tool = self.tools[remote] = McpTool(self, remote, name)
            return tool
        old = next((t for t in registry.REGISTRY if t.name == name), None)
        if isinstance(old, McpTool) and not old.enabled:
            old.adopt(self, remote)
        elif old is None:
            old = McpTool(self, remote, name)
            try:
                registry.register(old, provider="mcp")
            except ValueError:
                old = None
        else:
            old = None
        if old is None:
            self.say(("name", remote), "MCP %s : outil %r écarté — le nom "
                     "de fonction %s est déjà pris", self.name, remote[:80], name)
            return None
        self.tools[remote] = old
        return old

    def _defined(self, found: list[dict], era: str | None) -> dict:
        """La liste d'un serveur → {outil distant: sa définition}, choisie
        (`tools`, `exclude`, `max_tools`) et bornée ; les outils entrent
        au registre."""
        kept = {}
        for entry in found:
            remote = entry.get("name")
            if not isinstance(remote, str) or not remote or remote in kept \
                    or not self._wanted(remote):
                continue
            if len(kept) >= self.max_tools:
                self.say("max", "MCP %s : plus de %d outils, les suivants "
                         "sont écartés (max_tools, ou `tools` pour choisir)",
                         self.name, self.max_tools)
                break
            try:
                described = definition(entry, self.name, era == "modern")
            except ValueError as exc:
                self.say(("def", remote), "MCP %s : outil %r écarté — %s",
                         self.name, remote[:80], exc)
                continue
            if self._tool(remote) is not None:
                kept[remote] = described
        return kept

    def _relive(self) -> None:
        """Un outil est servi s'il est dans une liste : celle du serveur,
        ou celle d'un compte."""
        for remote, tool in self.tools.items():
            live = any(remote in seen for seen in self.seen.values()) \
                if self.per_account else tool.live
            tool.live = live

    def publish(self, found: list[dict]) -> None:
        """La liste d'un serveur ORDINAIRE → le registre. Un outil nouveau
        est enregistré (à la suite : l'ordre des fonctions déjà présentées
        ne bouge pas), un outil connu reçoit sa définition du jour, un
        outil disparu est désactivé — et retrouve sa place s'il revient."""
        kept = self._defined(found, self.era)
        for remote, described in kept.items():
            self.tools[remote].define(*described)
        for remote, tool in self.tools.items():
            if tool.live != (remote in kept):
                log.info("MCP %s : outil %s %s", self.name, tool.name,
                         "disponible" if remote in kept else "retiré par le "
                         "serveur")
            tool.live = remote in kept

    def definition(self, remote: str, owner: str | None) -> tuple | None:
        """(description, schéma, en-têtes) d'un outil d'un serveur à jeton
        par compte, telle que le serveur la donne à CE compte."""
        return self.defs.get(owner, {}).get(remote) if owner is not None else None

    def visible(self, owner: str | None) -> frozenset:
        """Les outils (noms distants) d'un serveur à jeton par compte que
        ce compte voit : ceux de sa liste, moins ceux qu'il a coupés."""
        if owner is None or owner not in self.holders:
            return frozenset()
        return self.seen.get(owner, frozenset()) - self.holders[owner]

    def shows(self, remote: str, owner: str | None) -> bool:
        if self.owner is not None:
            return owner == self.owner and not self.blocked \
                and remote not in self.disabled
        return not self.per_account or remote in self.visible(owner)

    def live(self) -> list[McpTool]:
        return [t for t in self.tools.values() if t.live]

    # ── découverte d'un serveur ordinaire ───────────────────────────────

    async def refresh(self) -> bool:
        """Une découverte. En échec, les outils déjà connus RESTENT
        présentés (une liste périmée vaut mieux qu'un prompt qui change à
        chaque coupure) : leur appel rendra l'erreur du moment."""
        link = self.shared
        try:
            async with asyncio.timeout(self.timeout):
                found = await link.list_tools()
        except (Failure, TimeoutError) as exc:
            error = getattr(exc, "message", "") or "no answer in time."
            if self.up is not False or error != self.error:
                log.warning("MCP %s (%s) injoignable — %s", self.name,
                            self.where, error)
            # L'ère et la session sont à re-sonder : le serveur a pu être
            # relancé, ou remplacé par une autre version.
            self.up, self.error = False, error
            link.era, link.session = None, ""
            return False
        self.publish(found)
        if self.up is not True:
            log.info("MCP %s (%s) : protocole %s (%s), %d outil(s)%s",
                     self.name, self.where, link.version,
                     "sans état" if link.era == "modern" else "à session"
                     if link.session else "sans session",
                     len(self.live()), " — " + ", ".join(
                         t.name for t in self.live()) if self.live() else "")
        self.up, self.error = True, ""
        return True

    # ── les comptes d'un serveur à jeton par compte ─────────────────────

    def lock(self, owner: str) -> asyncio.Lock:
        """Ce qui change le jeton ou la liste d'un compte, un à la fois."""
        return self._locks.setdefault(owner, asyncio.Lock())

    @staticmethod
    def _next(pause: float | None) -> float | None:
        """L'échéance d'une pause ; None : aucune (`refresh = 0`)."""
        return None if pause is None else time.monotonic() + pause

    async def _link(self, owner: str) -> Link | None:
        """Le lien du compte, ouvert avec son jeton s'il n'en a pas (lien
        évincé, premier appel) ; None : pas de jeton."""
        link = self.links.get(owner)
        if link is not None:
            self.links.move_to_end(owner)
            return link
        token = await asyncio.to_thread(mcp_tokens.token, owner, self.name)
        if token is None:
            return None
        link = Link(self, {**self.headers,
                           self.account_header: credential(self.account_header, token)}, owner)
        link.open()
        self.links[owner] = link
        while len(self.links) > MAX_LINKS:
            _, evicted = self.links.popitem(last=False)
            await self._retire(evicted)
        return link

    async def _retire(self, link: Link | None) -> None:
        if link is None:
            return
        if link.uses:
            self.draining.add(link)
        await link.retire()
        if not link.uses:
            self.draining.discard(link)

    async def discover(self, owner: str) -> str:
        """La liste des outils du compte, avec son jeton. Rend «» ou
        l'erreur (pour la page) ; la liste d'avant reste en cas d'échec."""
        async with self.lock(owner):
            link = await self._link(owner)
            if link is None:
                # Jeton retiré entre-temps (une course avec DELETE) : le
                # compte est oublié, la veille ne le rejoue pas.
                for state in (self.seen, self.defs, self.holders, self.due, self.ok):
                    state.pop(owner, None)
                self._relive()
                return "no token for this account."
            try:
                async with asyncio.timeout(self.timeout):
                    found = await link.list_tools()
            except (Failure, TimeoutError) as exc:
                error = getattr(exc, "message", "") or "no answer in time."
                failures = self.due.get(owner, (0.0, 0))[1] + 1
                self.due[owner] = (self._next(self.pause(failures)), failures)
                self.ok[owner] = False
                link.era, link.session = None, ""
                await asyncio.to_thread(mcp_tokens.used, owner, self.name, error)
                return error
            defined = self._defined(found, link.era)
            self.seen[owner] = frozenset(defined)
            self.defs[owner] = defined
            self.due[owner] = (self._next(self.pause(0, link.ttl)), 0)
            self.ok[owner] = True
            self._relive()
        await asyncio.to_thread(mcp_tokens.used, owner, self.name)
        return ""

    async def connect(self, owner: str, disabled: frozenset = frozenset()) -> str:
        """Un jeton posé ou remplacé (déjà en base) : l'ancien lien est
        retiré, la liste du compte redemandée aussitôt."""
        async with self.lock(owner):
            await self._retire(self.links.pop(owner, None))
            self.seen.pop(owner, None)
            self.defs.pop(owner, None)
            self.holders[owner] = disabled
            self.due[owner] = (0.0, 0)
        return await self.discover(owner)

    async def forget(self, owner: str) -> None:
        """Le compte n'a plus de jeton, ou plus le droit de s'en servir
        (bloqué) : son lien est retiré, sa liste oubliée."""
        async with self.lock(owner):
            await self._retire(self.links.pop(owner, None))
            for state in (self.seen, self.defs, self.holders, self.due, self.ok):
                state.pop(owner, None)
            self._relive()

    def cut(self, owner: str, disabled: frozenset) -> None:
        """Les outils que le compte coupe pour lui."""
        if owner in self.holders:
            self.holders[owner] = disabled

    # ── essai (l'assistant de la page) ──────────────────────────────────

    async def probe(self, token: str | None = None) -> dict:
        """Un essai de ces réglages avant de les enregistrer : la liste des
        outils, demandée sur un lien à part (avec `token`, la clé d'un
        compte, pour un serveur à jeton par compte). Rien n'est publié ni
        gardé. Rend {ok, needs_auth (le serveur refuse : 401/403), era,
        protocol, server_name (le nom qu'il se donne), tools: [{name,
        description, kept}], error} — `kept` : retenu par `tools` /
        `exclude`."""
        headers = dict(self.headers)
        if self.per_account and token:
            headers[self.account_header] = credential(self.account_header, token)
        link = Link(self, headers, "" if self.per_account or self.owner else None)
        link.open()
        try:
            async with asyncio.timeout(self.timeout):
                found = await link.list_tools()
            era, version = link.era, link.version
        except (Failure, TimeoutError) as exc:
            status = getattr(exc, "status", 0)
            return {"ok": False, "needs_auth": status in (401, 403),
                    "server_name": link.server_name,
                    "error": getattr(exc, "message", "") or "no answer in time."}
        finally:
            await link.close()
        listed = [t for t in found if isinstance(t.get("name"), str) and t["name"]]
        return {"ok": True, "needs_auth": False, "era": era, "protocol": version, "server_name": link.server_name, "error": "",
                "tools": [{"name": _clean(t["name"], 128),
                           "description": _clean(t.get("description") or t.get("title"), 300),
                           "kept": self._wanted(t["name"])} for t in listed]}

    # ── appels ──────────────────────────────────────────────────────────

    async def request(self, method: str, params: dict | None = None,
                      extra: dict | None = None, owner: str | None = None) -> dict:
        """Une requête au serveur, pour ce compte s'il est à jeton par
        compte. Lève Failure."""
        if self.owner is not None and owner != self.owner:
            # Défense en profondeur : le serveur d'un compte ne sert que lui.
            raise Failure("unavailable", f"the MCP server {self.name} is not "
                                         f"available for this account.")
        if not self.per_account:
            if self.shared is None:
                raise Failure("unavailable", f"the MCP server {self.name} is "
                                             f"not connected.")
            return await self.shared.request(method, params, extra)
        if owner is None or owner not in self.holders:
            raise Failure("unavailable", f"no token for the MCP server "
                          f"{self.name} — add one in Configuration → MCP.")
        link = self.links.get(owner)
        if link is None:
            async with self.lock(owner):
                link = await self._link(owner)
        if link is None:
            raise Failure("unavailable", f"no token for the MCP server "
                          f"{self.name} — add one in Configuration → MCP.")
        try:
            result = await link.request(method, params, extra)
        except Failure as exc:
            await asyncio.to_thread(mcp_tokens.used, owner, self.name, exc.message)
            raise
        await asyncio.to_thread(mcp_tokens.used, owner, self.name)
        return result

    # ── veille ──────────────────────────────────────────────────────────

    def pause(self, failures: int, ttl: float | None = None) -> float | None:
        """Secondes avant la prochaine découverte ; None = pas de période
        (attendre un signal). Après un échec : 10 s, 20 s, 40 s… jusqu'à
        la période. Avec un aléa, pour que les proxys d'un même parc ne
        frappent pas le serveur ensemble."""
        if failures:
            pause = min(5 * 2 ** min(failures, 10),
                        max(self.refresh_every, 60))
        elif self.refresh_every <= 0:
            return None
        else:
            pause = max(self.refresh_every, self.ttl if ttl is None else ttl)
        return pause * random.uniform(0.9, 1.1)

    async def _accounts(self) -> float | None:
        """Un passage sur les comptes dont l'échéance est venue, s'ils
        sont actifs. Rend l'attente avant la prochaine échéance."""
        active = await asyncio.to_thread(auth.live_owners)
        stored = await asyncio.to_thread(mcp_tokens.holders, self.name)
        # Un jeton retiré l'est par sa route (forget) ; ici, les comptes qui
        # ne sont plus actifs (bloqués).
        for owner in [o for o in self.holders if o not in active]:
            await self.forget(owner)
        for owner, disabled in stored.items():
            if owner in active and owner not in self.holders:
                # Un compte rétabli, ou un jeton posé par une autre
                # instance : découvert à ce passage.
                self.holders[owner] = disabled
                self.due[owner] = (0.0, 0)
        now = time.monotonic()
        due = [o for o in self.holders
               if (at := self.due.get(o, (0.0, 0))[0]) is not None and at <= now]
        gate = asyncio.Semaphore(PARALLEL)

        async def one(owner):
            async with gate:
                await self.discover(owner)
        await asyncio.gather(*(one(o) for o in due))
        tried = [ok for o, ok in self.ok.items() if o in self.holders]
        self.up = any(tried) if tried else None
        self.error = "" if self.up or not tried else \
            "no account could reach the server."
        waits = [at - time.monotonic() for at, _ in self.due.values()
                 if at is not None]
        return max(0.0, min(waits)) if waits else None

    async def watch(self) -> None:
        """La tâche du serveur : découvrir, attendre la période ou un
        signal de changement, recommencer."""
        failures = 0
        while True:
            started = time.monotonic()
            try:
                if self.per_account:
                    wait = await self._accounts()
                else:
                    ok = await self.refresh()
                    failures = 0 if ok else failures + 1
                    wait = self.pause(failures)
            except Exception:           # la tâche ne meurt jamais
                log.exception("MCP %s : découverte en échec", self.name)
                failures += 1
                wait = self.pause(failures)
            self.first.set()
            try:
                await asyncio.wait_for(self._stale.wait(), wait)
            except asyncio.TimeoutError:
                pass
            self._stale.clear()
            # Un signal répété (un modèle qui insiste sur un outil refusé)
            # ne fait pas une découverte par appel.
            await asyncio.sleep(max(0.0, started + MIN_GAP - time.monotonic()))
