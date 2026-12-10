"""
Un LIEN vers un serveur MCP : une connexion HTTP (Streamable HTTP), avec
ses en-têtes, l'ère et la version retenues, et la session de l'ère
héritée. Un serveur ordinaire en a un ; un serveur à jeton par compte, un
par compte (son jeton) — une session n'est ainsi jamais partagée entre
deux jetons.

Un lien RETIRÉ (jeton remplacé, compte bloqué, serveur modifié) ne sert
plus aux nouveaux appels ; il est fermé quand le dernier appel en cours
sur lui se termine.
"""

import asyncio
import contextlib
import itertools
import json
from typing import TYPE_CHECKING

import httpx2

from ...core.settings import log

from .protocol import (
    CLIENT,
    HEADER_MISMATCH,
    INVALID_PARAMS,
    LEGACY,
    MAX_BYTES,
    MAX_PAGES,
    MISSING_CAPABILITY,
    MODERN,
    UNSUPPORTED_VERSION,
    Failure,
    header_value,
    _META,
    _clean,
)

if TYPE_CHECKING:          # l'annotation seule : server.py importe ce module
    from .server import Server


class Link:
    """Une connexion à un serveur : `headers` sont ceux de toutes ses
    requêtes ; `owner` le compte dont le jeton est dans `headers` (None :
    les en-têtes de la configuration)."""

    def __init__(self, server: "Server", headers: dict, owner: str | None = None):
        self.server, self.headers, self.owner = server, headers, owner
        self.client: httpx2.AsyncClient | None = None
        self.era: str | None = None       # None : pas encore sondée
        self.version = MODERN
        self.session = ""
        self.ttl = 0.0                    # fraîcheur annoncée (`ttlMs`), en s
        self.server_name = ""             # le nom qu'il se donne (serverInfo)
        self.uses = 0                     # appels en cours
        self.retired = False
        self._ids = itertools.count(1)
        self._lock: asyncio.Lock | None = None

    @property
    def name(self) -> str:
        return self.server.name

    # ── connexion ───────────────────────────────────────────────────────

    def open(self) -> None:
        """Ouvre le client HTTP. Dans la boucle asyncio qui servira : le
        verrou lui est lié."""
        server = self.server
        self._lock = asyncio.Lock()
        self.era, self.session = None, ""
        # trust_env=False : une adresse du réseau du proxy, un HTTP_PROXY
        # d'environnement n'a pas à s'en mêler. Pas de redirection suivie :
        # les en-têtes d'authentification partiraient vers un autre hôte.
        self.client = httpx2.AsyncClient(
            timeout=httpx2.Timeout(server.timeout,
                                  connect=min(server.timeout, 10)),
            transport=server.transport, follow_redirects=False,
            trust_env=False, verify=server.verify_ssl)

    async def close(self) -> None:
        """Ferme la session (DELETE, ère héritée : le serveur peut la
        refuser par 405) puis le client."""
        if self.client is None:
            return
        client, self.client = self.client, None
        if self.era == "legacy" and self.session:
            try:
                await asyncio.wait_for(client.delete(
                    self.server.url, headers={**self.headers, **self._head("", {})}), 2)
            except (httpx2.HTTPError, asyncio.TimeoutError):
                pass
        await client.aclose()
        self.era, self.session = None, ""

    async def retire(self) -> None:
        """Ne sert plus : fermé tout de suite s'il est libre, sinon par
        le dernier appel en cours."""
        self.retired = True
        if not self.uses:
            await self.close()

    @contextlib.asynccontextmanager
    async def use(self):
        """La durée d'un appel sur ce lien : il n'est pas fermé pendant."""
        if self.client is None:
            raise Failure("unavailable", f"the MCP server {self.name} is "
                                         f"not connected.")
        self.uses += 1
        try:
            yield self
        finally:
            self.uses -= 1
            if self.retired and not self.uses:
                await self.close()
                self.server.draining.discard(self)

    # ── un message ──────────────────────────────────────────────────────

    def _frame(self, method: str, params: dict | None = None) -> dict:
        """La requête JSON-RPC. Ère moderne : la version, le client et
        ses capacités (aucune) voyagent dans chaque requête."""
        params = dict(params or {})
        if self.era != "legacy":
            params["_meta"] = {
                _META + "protocolVersion": self.version,
                _META + "clientInfo": CLIENT,
                _META + "clientCapabilities": {},
            }
        message = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
        if params:
            message["params"] = params
        return message

    def _head(self, method: str, params: dict, extra=None) -> dict:
        head = {"MCP-Protocol-Version": self.version}
        if self.era == "legacy":
            if self.session:
                head["Mcp-Session-Id"] = self.session
            return head
        head["Mcp-Method"] = method
        if isinstance(params.get("name"), str):
            head["Mcp-Name"] = header_value(params["name"])
        head.update(extra or {})
        return head

    async def _post(self, message: dict, head: dict):
        """Un POST = un message. Rend (statut HTTP, réponse JSON-RPC ou
        None, en-têtes). La réponse est celle qui porte l'`id` de la
        requête : le corps JSON, ou l'événement du flux SSE qui le clôt."""
        want, client = message.get("id"), self.client
        if client is None:              # fermé pendant l'appel (arrêt)
            raise Failure("unavailable", f"the MCP server {self.name} is "
                                         f"not connected.")
        request = client.build_request(
            "POST", self.server.url, json=message, headers={
                **self.headers,
                "Accept": "application/json, text/event-stream", **head})
        try:
            r = await client.send(request, stream=True)
            try:
                kind = r.headers.get("content-type", "") \
                    .split(";")[0].strip().lower()
                if kind == "text/event-stream":
                    reply = await self._stream(r, want)
                else:
                    reply = self._json(await self._body(r))
            finally:
                # Fermer le flux, c'est aussi ANNULER la requête (ère
                # moderne) : un appel abandonné au délai ne court plus.
                await r.aclose()
        except httpx2.TimeoutException:
            raise Failure("timeout", f"the MCP server {self.name} did not "
                                     f"answer in {int(self.server.timeout)} s.")
        except httpx2.HTTPError as exc:
            raise Failure("unavailable", f"the MCP server {self.name} is "
                          f"unreachable ({type(exc).__name__}).")
        return r.status_code, reply, r.headers

    def _too_large(self) -> Failure:
        return Failure("unavailable", f"the MCP server {self.name} sent a "
                       f"response of more than {MAX_BYTES} bytes.")

    async def _body(self, r) -> bytes:
        body = bytearray()
        async for chunk in r.aiter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise self._too_large()
        return bytes(body)

    @staticmethod
    def _json(raw):
        try:
            message = json.loads(raw)
        except ValueError:
            return None
        return message if isinstance(message, dict) else None

    async def _stream(self, r, want):
        """Le flux SSE d'une requête : des notifications, puis la réponse.
        Lignes `data:` jointes jusqu'à la ligne vide ; commentaires («:»,
        le maintien de connexion) et autres champs ignorés. Un flux fermé
        avant la réponse n'est PAS repris (`Last-Event-ID`, ère héritée) :
        c'est un échec."""
        async def lines():
            async for line in r.aiter_lines():
                yield line
            yield ""                    # un flux fini sans ligne vide

        size, data = 0, []
        async for line in lines():
            size += len(line) + 1
            if size > MAX_BYTES:
                raise self._too_large()
            if line:
                field, _, value = line.partition(":")
                if field == "data":
                    data.append(value.removeprefix(" "))
                continue
            message, data = self._json("\n".join(data)) if data else None, []
            if message is None:
                continue
            if message.get("method") == "notifications/tools/list_changed":
                self.server.changed(self.owner)
            if want is not None and message.get("id") == want and (
                    "result" in message or "error" in message):
                return message
        return None

    def _refused(self, status: int) -> Failure:
        """Un statut HTTP sans réponse JSON-RPC lisible."""
        if status in (401, 403):
            if self.owner is not None:
                # La clé du compte : c'est à lui de la changer.
                return Failure("unavailable", (
                    f"the MCP server {self.name} refused the token of this "
                    f"account (HTTP {status}) — update it in Configuration "
                    f"→ MCP."), status=status)
            # Le détail (en-têtes) regarde l'administrateur : il est au
            # journal, pas chez le modèle.
            return Failure("unavailable", f"the MCP server {self.name} "
                           f"refused the credentials of this proxy (HTTP "
                           f"{status}).", status=status)
        if status == 429:
            return Failure("too_many_requests", f"the MCP server "
                           f"{self.name} asks to slow down (HTTP 429).", status=status)
        if 200 <= status < 300:
            return Failure("unavailable", f"the MCP server {self.name} "
                           f"sent an unreadable response.", status=status)
        return Failure("unavailable", f"the MCP server {self.name} "
                                      f"returned HTTP {status}.", status=status)

    def _result(self, status: int, reply) -> dict:
        """Le `result` d'une réponse, ou l'échec qu'elle dit. Une erreur
        JSON-RPC est une erreur de PROTOCOLE (outil inconnu, requête mal
        formée, panne du serveur) — pas celle d'un outil, qui arrive dans
        un résultat (`isError`)."""
        if reply is not None and isinstance(reply.get("result"), dict):
            return reply["result"]
        error = reply.get("error") if reply is not None else None
        if not isinstance(error, dict):
            raise self._refused(status)
        code = error.get("code")
        if code == UNSUPPORTED_VERSION:
            self.era = None             # le serveur a changé : re-sonder
        raise Failure(
            "invalid_input" if code == INVALID_PARAMS else "unavailable",
            f"the MCP server {self.name} answered an error ({code}): "
            f"{_clean(error.get('message'), 300) or 'no message'}",
            code if isinstance(code, int) else None, status)

    # ── ère, session ────────────────────────────────────────────────────

    async def _connect(self, expired: str | None = None) -> None:
        """Sonde l'ère du serveur au premier échange ; `expired` : la
        session qu'un 404 vient de dire close — rouverte, sauf si un
        appel concurrent l'a déjà fait."""
        async with self._lock:
            if expired is not None:
                if self.session == expired:
                    self.session = ""
                    await self._initialize()
            elif self.era is None:
                await self._detect()

    async def _detect(self) -> None:
        """Une requête moderne d'abord (`server/discover`, que tout
        serveur moderne implémente). Il y répond : moderne. Il rend une
        erreur que seul un serveur moderne connaît : moderne aussi, la
        requête est à corriger. Tout autre refus : serveur hérité, on
        ouvre par `initialize`."""
        self.era, self.version, self.session = None, MODERN, ""
        status, reply, _ = await self._post(
            self._frame("server/discover"), self._head("server/discover", {}))
        result = reply.get("result") if reply else None
        error = reply.get("error") if reply else None
        code = error.get("code") if isinstance(error, dict) else None
        offered = None
        if isinstance(result, dict) and "resultType" in result:
            self._named(result)
            offered = result.get("supportedVersions")
            if not isinstance(offered, list) or MODERN in offered:
                self.era = "modern"
                return
        elif code == UNSUPPORTED_VERSION:
            data = error.get("data")
            offered = data.get("supported") if isinstance(data, dict) else None
        elif code in (HEADER_MISMATCH, MISSING_CAPABILITY):
            self._result(status, reply)
        elif status in (401, 403, 429) or status >= 500:
            raise self._refused(status)
        if isinstance(offered, list) and not set(offered) & set(LEGACY):
            raise Failure("unavailable", (
                f"the MCP server {self.name} speaks none of the protocol "
                f"versions of this proxy (it offers "
                f"{_clean(', '.join(map(str, offered)), 120)})."))
        await self._initialize()

    def _named(self, result: dict) -> None:
        """Le nom que le serveur se donne (`serverInfo.name`), borné : de
        quoi proposer un nom à la page."""
        info = result.get("serverInfo")
        if isinstance(info, dict):
            self.server_name = _clean(info.get("name"), 64)

    async def _initialize(self) -> None:
        """Ère héritée : `initialize` (sans session ni en-tête de
        version), la version retenue par le serveur, sa session s'il en
        donne une, puis `notifications/initialized`."""
        self.session = ""
        message = {"jsonrpc": "2.0", "id": next(self._ids),
                   "method": "initialize", "params": {
                       "protocolVersion": LEGACY[0], "capabilities": {},
                       "clientInfo": CLIENT}}
        status, reply, headers = await self._post(message, {})
        result = self._result(status, reply)
        self._named(result)
        version = result.get("protocolVersion")
        if version not in LEGACY:
            raise Failure("unavailable", (
                f"the MCP server {self.name} speaks a protocol version "
                f"this proxy does not ({_clean(str(version), 40)})."))
        self.era, self.version = "legacy", version
        self.session = headers.get("mcp-session-id", "")
        status, _, _ = await self._post(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            self._head("", {}))
        if status >= 400:
            raise self._refused(status)

    async def request(self, method: str, params: dict | None = None,
                      extra: dict | None = None) -> dict:
        """Une requête, et son `result`. Lève Failure. Session expirée
        (404 sous un `Mcp-Session-Id`) : une nouvelle est ouverte, et la
        requête rejouée UNE fois — un 404 ne l'a pas exécutée."""
        async with self.use():
            await self._connect()
            for retry in (True, False):
                session = self.session
                status, reply, _ = await self._post(
                    self._frame(method, params),
                    self._head(method, params or {}, extra))
                if retry and status == 404 and session and self.era == "legacy":
                    log.info("MCP %s : session expirée, rouverte", self.name)
                    await self._connect(expired=session)
                    continue
                return self._result(status, reply)

    # ── découverte ──────────────────────────────────────────────────────

    async def list_tools(self) -> list[dict]:
        """`tools/list`, toutes pages suivies par leur curseur (opaque).
        La fraîcheur retenue est la plus courte des pages."""
        found, cursor, seen, ttl = [], None, set(), None
        for _ in range(MAX_PAGES):
            result = await self.request(
                "tools/list", {"cursor": cursor} if cursor else None)
            page = result.get("tools")
            if not isinstance(page, list):
                raise Failure("unavailable", f"the MCP server {self.name} "
                                             f"sent an unreadable tool list.")
            found += [t for t in page if isinstance(t, dict)]
            fresh = result.get("ttlMs")
            fresh = fresh / 1000 if isinstance(fresh, (int, float)) \
                and not isinstance(fresh, bool) and fresh > 0 else 0.0
            ttl = fresh if ttl is None else min(ttl, fresh)
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                break
            seen.add(cursor)
        else:
            self.server.say("pages", "MCP %s : liste d'outils coupée à %d pages",
                            self.name, MAX_PAGES)
        self.ttl = ttl or 0.0
        return found
