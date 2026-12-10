"""Le client MCP (llm_proxy/tools/mcp.py), face à un FAUX serveur MCP joué
par httpx2.MockTransport : aucun réseau. Le faux serveur parle l'une des
deux ères du protocole (moderne, sans état ; héritée, à `initialize` et
session), répond en JSON ou en flux SSE, pagine, oublie ses sessions,
s'éteint. Le registre des outils hébergés est remplacé par une liste
vide, la configuration posée par les tables passées à mcp.Server.

Un test par comportement ; les familles d'entrées sont des tables, et
l'assertion nomme l'entrée fautive."""

import asyncio
import json

import httpx2
import pytest
from fastapi.testclient import TestClient

from fakes import admin_and_user, bearer, go, everywhere
from llm_proxy import app, tools
from llm_proxy.access import auth, fairshare
from llm_proxy.core import config, identity, reload
from llm_proxy.surfaces import anthropic_api, chat_api, responses_api
from llm_proxy.storage import mcp_servers
from llm_proxy.tools import mcp, web_search
from llm_proxy.tools.mcp import personal

URL = "http://mcp.test/mcp"
HOSTED = tools.Hosted           # le vrai : la fixture `proxy` le remplace
SEARCH = {"name": "search", "description": "Search the docs.",
          "inputSchema": {"type": "object", "properties": {
              "q": {"type": "string"}}, "required": ["q"]}}
READ = {"name": "page.read", "title": "Read a page",
        "inputSchema": {"type": "object"}}


def text(value: str, **more) -> dict:
    return {"content": [{"type": "text", "text": value}], **more}


class FakeMcp:
    """Un serveur MCP. `era` : «modern» (refuse `initialize`, exige les
    en-têtes et `_meta` de chaque requête) ou «legacy» (exige la session
    ouverte par `initialize`, ne connaît pas `server/discover`). `seen` :
    (méthode, en-têtes, corps) de chaque requête reçue. `tokens` : à la
    place de `defs`, la liste de chaque `Authorization` reçu (un serveur
    à jeton par compte) ; un autre jeton reçoit 401, et une session ne
    vaut que pour le jeton qui l'a ouverte."""

    def __init__(self, era="modern", sse=False, defs=(SEARCH,), page=0,
                 version="2025-06-18"):
        self.era, self.sse, self.page, self.version = era, sse, page, version
        self.defs = list(defs)
        self.results = {}           # outil → résultat, erreur ou fonction
        self.sessions, self.opened = set(), 0
        self.amnesia = False        # toute session est aussitôt oubliée
        self.down = False
        self.status = 0             # ce statut, sans corps, à toute requête
        self.delay = 0.0
        self.offers = None          # versions d'un refus -32022
        self.tokens = None          # Authorization → sa liste d'outils
        self.owners = {}            # session → l'Authorization qui l'a ouverte
        self.seen = []

    def methods(self):
        return [m for m, _, _ in self.seen]

    def reply(self, body, payload, status=200, headers=None):
        message = {"jsonrpc": "2.0", "id": body.get("id"), **payload}
        if status == 200 and self.sse:
            # Un commentaire de maintien, une notification, puis la
            # réponse en plusieurs lignes `data:` — sans ligne vide finale.
            note = json.dumps({"jsonrpc": "2.0",
                               "method": "notifications/tools/list_changed"})
            lines = json.dumps(message, indent=1, ensure_ascii=False) \
                .split("\n")
            stream = (": ping\r\n\r\nevent: message\r\ndata: " + note
                      + "\r\n\r\nid: 7\r\n"
                      + "\r\n".join("data: " + line for line in lines))
            return httpx2.Response(200, content=stream.encode(), headers={
                "content-type": "text/event-stream", **(headers or {})})
        return httpx2.Response(status, json=message, headers=headers)

    def error(self, body, code, message, status=200, data=None):
        error = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return self.reply(body, {"error": error}, status)

    async def __call__(self, request):
        if self.down:
            raise httpx2.ConnectError("connexion refusée")
        if request.method == "DELETE":
            self.seen.append(("DELETE", request.headers, None))
            self.sessions.discard(request.headers.get("mcp-session-id"))
            return httpx2.Response(200)
        body = json.loads(request.content)
        method, params = body.get("method"), body.get("params") or {}
        self.seen.append((method, request.headers, body))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.status:
            return httpx2.Response(self.status)
        who = request.headers.get("authorization")
        if self.tokens is not None and who not in self.tokens:
            return httpx2.Response(401)
        if self.era == "modern":
            meta = params.get("_meta") or {}
            version = meta.get("io.modelcontextprotocol/protocolVersion")
            if self.offers is not None:
                return self.error(body, -32022, "Unsupported protocol version",
                                  400, {"supported": self.offers})
            if version != mcp.MODERN \
                    or request.headers.get("mcp-protocol-version") != version \
                    or request.headers.get("mcp-method") != method \
                    or "io.modelcontextprotocol/clientCapabilities" not in meta:
                return self.error(body, -32020, "Header mismatch", 400)
            if method == "server/discover":
                return self.reply(body, {"result": {
                    "resultType": "complete",
                    "supportedVersions": [mcp.MODERN],
                    "capabilities": {"tools": {}}}})
        elif method == "initialize":
            self.opened += 1
            session = f"session-{self.opened}"
            self.owners[session] = who
            if not self.amnesia:
                self.sessions.add(session)
            return self.reply(body, {"result": {
                "protocolVersion": self.version, "capabilities": {"tools": {}},
                "serverInfo": {"name": "faux", "version": "1"}}},
                headers={"Mcp-Session-Id": session})
        elif "mcp-session-id" not in request.headers:
            return self.error(body, -32000, "Bad Request: no session", 400)
        elif request.headers["mcp-session-id"] not in self.sessions \
                or self.owners.get(request.headers["mcp-session-id"]) != who:
            return httpx2.Response(404)
        elif method == "notifications/initialized":
            return httpx2.Response(202)
        if method == "tools/list":
            defs = self.defs if self.tokens is None else self.tokens[who]
            start = int(params.get("cursor") or 0)
            end = start + self.page if self.page else len(defs)
            result = {"tools": defs[start:end], "ttlMs": 60_000}
            if end < len(defs):
                result["nextCursor"] = str(end)
            return self.reply(body, {"result": result})
        if method == "tools/call":
            result = self.results.get(params.get("name"),
                                      text(json.dumps(params.get("arguments"),
                                                      ensure_ascii=False)))
            if callable(result):
                result = result(params)
            return self.reply(body, result if "error" in result
                              else {"result": result})
        return self.error(body, -32601, "Method not found", 404)


@pytest.fixture(autouse=True)
def registre(monkeypatch):
    """Un registre vide : les outils MCP s'y enregistrent, rien d'autre
    n'y est. Et pas d'attente entre deux découvertes."""
    monkeypatch.setattr(tools, "REGISTRY", [])
    everywhere(monkeypatch, mcp, "MIN_GAP", 0)
    return tools.REGISTRY


def serveur(fake, name="docs", **table) -> mcp.Server:
    server = mcp.Server(name, {"url": URL, **table},
                        transport=httpx2.MockTransport(fake))
    return server


async def decouvre(fake, **table) -> mcp.Server:
    server = serveur(fake, **table)
    server.open()
    assert await server.refresh(), server.error
    return server


async def appel(name, args=None) -> tools.Result:
    """Par l'exécuteur du proxy, comme une surface ou /v1/tools."""
    return await tools.Hosted().run(name, json.dumps(args or {}), 0)


# ── les deux ères ───────────────────────────────────────────────────────

def test_serveur_moderne_sans_etat_ni_session():
    """Ère moderne : aucune `initialize`, chaque requête porte sa version
    et ses en-têtes ; les outils deviennent des fonctions du proxy."""
    fake = FakeMcp(defs=(SEARCH, READ))

    async def scenario():
        server = await decouvre(fake)
        result = await appel("docs_search", {"q": "llama"})
        await server.close()
        return server, result

    server, result = go(scenario())
    assert fake.methods() == ["server/discover", "tools/list", "tools/call"]
    assert (server.era, server.ttl) == (None, 60.0)     # fermé ; ttlMs lu
    for method, headers, body in fake.seen:
        assert headers["mcp-protocol-version"] == mcp.MODERN, method
        assert headers["mcp-method"] == method
        assert "mcp-session-id" not in headers
        assert "text/event-stream" in headers["accept"] \
            and "application/json" in headers["accept"]
        meta = body["params"]["_meta"]
        assert meta["io.modelcontextprotocol/clientInfo"]["name"] == "llm-proxy"
    assert fake.seen[-1][1]["mcp-name"] == "search"
    assert fake.seen[-1][2]["params"]["arguments"] == {"q": "llama"}
    assert (result.text, result.error) == ('{"q": "llama"}', None)
    assert result.meta == {"server": "docs", "tool": "search"}

    # Les fonctions : préfixées du serveur, le point du nom MCP remplacé,
    # la description du serveur (ou son titre), son schéma.
    by_name = {t.name: t for t in tools.REGISTRY}
    assert list(by_name) == ["docs_search", "docs_page_read"]
    spec = by_name["docs_search"].spec(frozenset(by_name))
    assert spec == {"type": "function", "function": {
        "name": "docs_search", "description": "Search the docs.",
        "parameters": SEARCH["inputSchema"]}}
    assert by_name["docs_page_read"].spec(())["function"]["description"] \
        == "Read a page"
    # Ce qui les déclare sur /v1/chat/completions.
    assert {"docs_search", "mcp:docs", "mcp"} <= tools.kinds()
    assert not tools.enabled()                  # serveur fermé : plus actifs


def test_serveur_herite_initialize_session_sse_pagination():
    """Ère héritée : la requête moderne est refusée sans erreur moderne →
    `initialize`, `notifications/initialized`, puis tout sous la session.
    Réponses en flux SSE, liste en trois pages."""
    more = {"name": "third", "inputSchema": {"type": "object"}}
    fake = FakeMcp("legacy", sse=True, defs=(SEARCH, READ, more), page=1)

    async def scenario():
        server = await decouvre(fake)
        stale = server._stale.is_set()
        result = await appel("docs_search", {"q": "é"})
        await server.close()
        return server, stale, result

    server, stale, result = go(scenario())
    assert fake.methods() == [
        "server/discover", "initialize", "notifications/initialized",
        "tools/list", "tools/list", "tools/list", "tools/call", "DELETE"]
    assert "mcp-session-id" not in fake.seen[1][1]
    assert "mcp-protocol-version" not in fake.seen[1][1]
    assert fake.seen[1][2]["params"]["protocolVersion"] == mcp.LEGACY[0]
    for method, headers, body in fake.seen[2:]:
        assert headers["mcp-session-id"] == "session-1", method
        # La version que le SERVEUR a retenue, pas celle demandée.
        assert headers["mcp-protocol-version"] == "2025-06-18", method
        assert "mcp-method" not in headers
        assert body is None or "_meta" not in body.get("params", {}), method
    assert [b.get("params", {}).get("cursor") for _, _, b in fake.seen[3:6]] \
        == [None, "1", "2"]
    assert [t.name for t in tools.REGISTRY] \
        == ["docs_search", "docs_page_read", "docs_third"]
    assert result.text == '{"q": "é"}'
    # `notifications/tools/list_changed` lue dans le flux : la prochaine
    # découverte est avancée.
    assert stale


def test_ere_et_version():
    """Qui parle quoi : l'ère retenue, ou le refus."""
    cases = {
        # serveur moderne qui n'offre que des versions héritées (double ère)
        "double": (dict(era="legacy"), None, ("legacy", "2025-06-18")),
        "aucune version commune": (dict(offers=["2030-01-01"]),
                                   "speaks none of the protocol versions",
                                   None),
        "version héritée inconnue": (dict(era="legacy", version="2024-11-05"),
                                     "speaks a protocol version", None),
    }
    for label, (options, refusal, expected) in cases.items():
        offers = options.pop("offers", None)
        fake = FakeMcp(**options)
        fake.offers = offers
        tools.REGISTRY.clear()

        async def scenario():
            server = serveur(fake)
            server.open()
            ok = await server.refresh()
            state = (server.era, server.version)
            await server.close()
            return ok, state, server.error

        ok, state, error = go(scenario())
        if refusal:
            assert not ok and refusal in error, label
        else:
            assert ok and state == expected, label


def test_session_expiree_rouverte_une_fois():
    """404 sous une session : le client en ouvre une autre et rejoue la
    requête — une fois. Un serveur qui oublie tout rend une erreur, pas
    une boucle."""
    fake = FakeMcp("legacy")

    async def scenario():
        server = await decouvre(fake)
        fake.sessions.clear()
        first = await appel("docs_search", {"q": "a"})
        fake.sessions.clear()
        fake.amnesia = True
        second = await appel("docs_search", {"q": "b"})
        await server.close()
        return first, second

    first, second = go(scenario())
    assert (first.text, first.error) == ('{"q": "a"}', None)
    assert fake.methods()[4:9] == [
        "tools/call", "initialize", "notifications/initialized", "tools/call",
        "tools/call"]
    assert fake.seen[7][1]["mcp-session-id"] == "session-2"
    assert second.error == "unavailable" and "HTTP 404" in second.text
    assert fake.opened == 3                     # une seule réouverture


# ── résultats et échecs ─────────────────────────────────────────────────

def test_resultats_rendus_en_texte():
    """`tools/call` → Result : le texte tel quel, le reste par une ligne
    qui dit ce qui manque, l'erreur de l'outil avec son code."""
    png = "QUJD" * 100
    cases = {
        "textes": (
            {"content": [{"type": "text", "text": "un"},
                         {"type": "text", "text": "deux"}]},
            "un\n\ndeux", None, {}),
        "erreur de l'outil": (
            text("date must be in the future", isError=True),
            "Error: date must be in the future", "failed", {}),
        "erreur muette": (
            {"content": [], "isError": True},
            "Error: the tool reported an error without a message.",
            "failed", {}),
        "image": (
            {"content": [{"type": "text", "text": "voici"},
                         {"type": "image", "data": png,
                          "mimeType": "image/png"}]},
            "voici\n\n[image content omitted: image/png, 300 bytes — this "
            "proxy returns text only]", None, {"omitted": ["image/png"]}),
        "audio": (
            {"content": [{"type": "audio", "data": "QUJD",
                          "mimeType": "audio/wav"}]},
            "[audio content omitted: audio/wav, 3 bytes — this proxy "
            "returns text only]", None, {"omitted": ["audio/wav"]}),
        "ressource textuelle": (
            {"content": [{"type": "resource", "resource": {
                "uri": "file:///a.rs", "mimeType": "text/x-rust",
                "text": "fn main() {}"}}]},
            "[resource file:///a.rs]\nfn main() {}", None, {}),
        "ressource binaire": (
            {"content": [{"type": "resource", "resource": {
                "uri": "file:///a.bin", "blob": "QUJD"}}]},
            "[resource content omitted: file:///a.bin, 3 bytes — this "
            "proxy returns text only]", None, {"omitted": ["resource"]}),
        "lien": (
            {"content": [{"type": "resource_link", "name": "Guide",
                          "uri": "https://docs.test/guide",
                          "description": "Le guide.",
                          "mimeType": "text/html"}]},
            "[resource link: Guide — https://docs.test/guide (text/html)] "
            "Le guide.", None, {}),
        "structuré seul": (
            {"content": [], "structuredContent": {"t": 22.5}},
            '{"t": 22.5}', None, {"structured": {"t": 22.5}}),
        "structuré doublé d'un texte": (
            text("22,5 °C", structuredContent={"t": 22.5}),
            "22,5 °C", None, {"structured": {"t": 22.5}}),
        "vide": ({"content": []}, "The tool returned no content.", None, {}),
        "demande une saisie": (
            {"resultType": "input_required", "inputRequests": {}},
            "Error: this tool asks for input from the user (elicitation or "
            "sampling), which this proxy cannot provide.", "unsupported",
            None),
        "erreur de protocole, paramètres": (
            {"error": {"code": -32602, "message": "Unknown tool:\nsearch"}},
            "Error: the MCP server docs answered an error (-32602): Unknown "
            "tool: search", "invalid_input", None),
        "erreur de protocole, serveur": (
            {"error": {"code": -32603, "message": "boom"}},
            "Error: the MCP server docs answered an error (-32603): boom",
            "unavailable", None),
    }
    fake = FakeMcp()

    async def scenario():
        server = await decouvre(fake)
        out = {}
        for label, (result, *_) in cases.items():
            fake.results["search"] = result
            out[label] = await appel("docs_search")
        await server.close()
        return out

    for label, got in go(scenario()).items():
        _, wanted, code, meta = cases[label]
        assert (got.text, got.error) == (wanted, code), label
        if meta is not None:
            assert got.meta == {"server": "docs", "tool": "search", **meta}, \
                label


def test_lien_de_ressource_en_source():
    """Un lien http(s) est aussi une source, pour les annotations du
    client ; un lien d'un autre schéma n'en est pas une."""
    result = mcp.render({"content": [
        {"type": "resource_link", "name": "Guide", "uri": "https://d.test/g"},
        {"type": "resource_link", "name": "Local", "uri": "file:///x"}]},
        "docs", "search")
    assert result.sources == (tools.Source("https://d.test/g", "Guide"),)


def test_echecs_du_serveur():
    """Le serveur ne répond pas comme il faut : toujours un Result en
    erreur, jamais une exception — et le code qui convient."""
    cases = {
        "éteint": (dict(down=True), "unavailable", "unreachable"),
        "identifiants refusés": (dict(status=401), "unavailable",
                                 "refused the credentials"),
        "ralentir": (dict(status=429), "too_many_requests", "slow down"),
        "panne": (dict(status=500), "unavailable", "HTTP 500"),
        "trop lent": (dict(delay=0.5), "timeout", "timed out after"),
    }
    for label, (state, code, said) in cases.items():
        fake = FakeMcp()
        tools.REGISTRY.clear()

        async def scenario():
            server = await decouvre(fake, timeout=0.1)
            vars(fake).update(state)
            result = await appel("docs_search", {"q": "x"})
            fake.delay = 0
            await server.close()
            return result

        result = go(scenario())
        assert result.error == code and said in result.text, (label, result)
        assert result.text.startswith("Error: "), label


# ── découverte ──────────────────────────────────────────────────────────

async def jusqua(condition, tries=400):
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition jamais atteinte")


def test_serveur_eteint_au_demarrage_puis_liste_qui_change():
    """start() rend la main serveur éteint ; ses outils s'enregistrent
    quand il répond ; un outil retiré est désactivé et garde sa place ;
    une coupure ne retire rien ; stop() ferme la session."""
    fake = FakeMcp("legacy", defs=(SEARCH, READ))
    fake.down = True

    async def scenario():
        server = serveur(fake)
        await mcp.start([server])
        seen = [(server.up, [t.name for t in tools.enabled()])]

        fake.down = False
        server.changed()
        await jusqua(lambda: server.up)
        seen.append([t.name for t in tools.enabled()])
        result = await appel("docs_page_read")

        fake.defs = [READ, dict(SEARCH, name="find")]
        server.changed()
        await jusqua(lambda: len(tools.REGISTRY) == 3)
        seen.append([t.name for t in tools.enabled()])

        fake.down = True
        server.changed()
        await jusqua(lambda: server.up is False)
        seen.append([t.name for t in tools.enabled()])
        lost = await appel("docs_find")

        fake.down = False
        fake.defs = [SEARCH, READ]
        server.changed()
        await jusqua(lambda: server.up)
        seen.append([t.name for t in tools.enabled()])
        state = mcp.status() or [dict(up=server.up, era=server.era)]
        await mcp.stop()
        return seen, result, lost, state

    seen, result, lost, state = go(scenario())
    assert seen == [
        (False, []),
        ["docs_search", "docs_page_read"],
        ["docs_page_read", "docs_find"],         # search retiré
        ["docs_page_read", "docs_find"],         # coupure : rien ne bouge
        ["docs_search", "docs_page_read"],       # revenu, à sa place
    ]
    assert result.error is None
    assert lost.error == "unavailable"
    assert state[0]["up"] is True and state[0]["era"] == "legacy"
    assert fake.methods()[-1] == "DELETE"
    assert [t.name for t in tools.REGISTRY] \
        == ["docs_search", "docs_page_read", "docs_find"]
    assert not tools.enabled() and not mcp._TASKS


def test_demarrage_n_attend_pas_un_serveur_lent(monkeypatch):
    everywhere(monkeypatch, mcp, "STARTUP_WAIT", 0.05)
    fake = FakeMcp()
    fake.delay = 0.2

    async def scenario():
        server = serveur(fake)
        loop = asyncio.get_running_loop()
        started = loop.time()
        await mcp.start([server, serveur(fake, "off", enabled=False)])
        waited = loop.time() - started
        early = [t.name for t in tools.enabled()]
        await jusqua(lambda: server.up)
        late = [t.name for t in tools.enabled()]
        await mcp.stop()
        return waited, early, late

    waited, early, late = go(scenario())
    assert waited < 0.19 and early == [] and late == ["docs_search"]


def test_outils_choisis_bornes_ecartes(monkeypatch):
    """Ce qui entre dans le prompt est choisi (`tools`, `exclude`,
    `max_tools`) et borné (description, schéma) ; une définition
    inutilisable écarte SON outil, pas les autres."""
    everywhere(monkeypatch, mcp, "DESCRIPTION_CHARS", 20)
    everywhere(monkeypatch, mcp, "SCHEMA_CHARS", 200)
    obj = {"type": "object"}
    defs = [
        {"name": "get_a", "description": "x" * 50 + "\x00", "inputSchema": obj},
        {"name": "get_b", "inputSchema": {**obj, "$schema": "http://j/s"}},
        {"name": "get_secret", "inputSchema": obj},
        {"name": "delete_all", "inputSchema": obj},
        {"name": "get_huge", "inputSchema": {**obj, "description": "y" * 300}},
        {"name": "get_null", "inputSchema": None},
        {"name": "get_array", "inputSchema": {"type": "array"}},
        {"name": "get_a", "inputSchema": obj},          # doublon
        {"name": "", "inputSchema": obj},
        {"name": "get_c", "inputSchema": obj},
        {"name": "get_d", "inputSchema": obj},
    ]
    fake = FakeMcp(defs=defs)

    async def scenario():
        server = await decouvre(fake, tools=["get_*"], exclude=["*secret"],
                                max_tools=3, prefix="")
        await server.close()

    go(scenario())
    specs = {t.name: t.spec(())["function"] for t in tools.REGISTRY}
    assert list(specs) == ["get_a", "get_b", "get_c"]
    assert specs["get_a"]["description"] == "x" * 20 + "…"
    assert specs["get_b"] == {
        "name": "get_b", "parameters": obj,
        "description": "Tool get_b of the MCP server docs."}


def test_noms_de_fonction_et_collisions():
    cases = {
        ("docs", "search"): "docs_search",
        ("", "search"): "search",
        ("docs", "admin.tools.list"): "docs_admin_tools_list",
        ("docs", "créer page"): "docs_cr_er_page",
    }
    for (prefix, remote), wanted in cases.items():
        assert mcp.function_name(prefix, remote) == wanted, (prefix, remote)
    # Trop long : coupé, fini par un condensé — unique, et stable.
    long_a, long_b = "t" * 128, "t" * 127 + "u"
    names = [mcp.function_name("docs", n) for n in (long_a, long_b, long_a)]
    assert all(len(n) == 64 for n in names)
    assert names[0] == names[2] != names[1]

    # Deux serveurs, le même outil : deux fonctions. Un nom déjà pris
    # (ici par l'autre écriture du même nom) : l'outil est écarté.
    one = FakeMcp(defs=(SEARCH, {"name": "a.b", "inputSchema": {
        "type": "object"}}, {"name": "a_b", "inputSchema": {"type": "object"}}))
    two = FakeMcp()

    async def scenario():
        first = await decouvre(one)
        second = await decouvre(two, name="wiki")
        fake_names = [t.name for t in tools.enabled()]
        await first.close()
        await second.close()
        return fake_names

    assert go(scenario()) == ["docs_search", "docs_a_b", "wiki_search"]
    assert one.methods().count("tools/call") == 0


def test_parametres_recopies_en_en_tetes():
    """`x-mcp-header` : la valeur du paramètre part aussi en en-tête
    `Mcp-Param-<nom>`, encodée s'il le faut ; une annotation interdite
    écarte l'outil."""
    values = {
        "us-west1": "us-west1",
        "Hello, 世界": "=?base64?SGVsbG8sIOS4lueVjA==?=",
        " padded ": "=?base64?IHBhZGRlZCA=?=",
        "line1\nline2": "=?base64?bGluZTEKbGluZTI=?=",
        "=?base64?literal?=": "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?=",
        42: "42", True: "true", False: "false",
    }
    for value, wanted in values.items():
        assert mcp.header_value(value) == wanted, repr(value)

    region = {"type": "string", "x-mcp-header": "Region"}
    refused = {
        "nom vide": {"properties": {"a": {"type": "string",
                                          "x-mcp-header": ""}}},
        "hors syntaxe": {"properties": {"a": {"type": "string",
                                              "x-mcp-header": "a b"}}},
        "nombre": {"properties": {"a": {"type": "number",
                                        "x-mcp-header": "A"}}},
        "doublon": {"properties": {"a": region, "b": dict(
            region, **{"x-mcp-header": "region"})}},
        "sous items": {"properties": {"a": {"type": "array",
                                            "items": region}}},
        "sous anyOf": {"anyOf": [{"properties": {"a": region}}]},
    }
    for label, schema in refused.items():
        with pytest.raises(ValueError):
            mcp.param_headers({"type": "object", **schema})
        assert label
    # Une PROPRIÉTÉ nommée «x-mcp-header» n'est pas une annotation.
    assert mcp.param_headers({"type": "object", "properties": {
        "x-mcp-header": {"type": "string"}}}) == ()

    sql = {"name": "sql", "inputSchema": {"type": "object", "properties": {
        "region": region, "query": {"type": "string"},
        "opts": {"type": "object", "properties": {
            "dry": {"type": "boolean", "x-mcp-header": "Dry-Run"}}}}}}
    bad = {"name": "bad", "inputSchema": {"type": "object",
                                          **refused["sous items"]}}
    fake = FakeMcp(defs=(sql, bad))

    async def scenario():
        server = await decouvre(fake)
        await appel("docs_sql", {"region": "é", "opts": {"dry": True}})
        await appel("docs_sql", {"query": "select 1", "region": None})
        wrong = await appel("docs_sql", {"region": 1.5})
        await server.close()
        return wrong

    wrong = go(scenario())
    assert [t.name for t in tools.REGISTRY] == ["docs_sql"]
    calls = [h for m, h, _ in fake.seen if m == "tools/call"]
    assert len(calls) == 2                       # le troisième n'est pas parti
    assert (calls[0]["mcp-param-region"], calls[0]["mcp-param-dry-run"]) \
        == ("=?base64?w6k=?=", "true")
    assert not [k for k in calls[1] if k.startswith("mcp-param-")]
    assert wrong.error == "invalid_input" and "`region`" in wrong.text


# ── configuration ───────────────────────────────────────────────────────

def test_configuration():
    """[tools.mcp] : une sous-table par serveur, les valeurs simples sont
    les réglages communs. Les en-têtes partent à chaque requête ; un
    secret absent n'est pas envoyé à moitié."""
    servers = mcp.load({
        "timeout": 30,
        "docs": {"url": URL, "headers": {
            "Authorization": "Bearer abc", "X-Api-Key": "",
            "X-Other": "Bearer "}, "tools": "search, get_*", "refresh": 0},
        "off": {"url": "https://mcp.example.org/mcp?key=secret",
                "enabled": False},
    })
    docs, off = servers
    assert (docs.name, docs.enabled, docs.prefix) == ("docs", True, "docs")
    assert docs.headers["Authorization"] == "Bearer abc"
    assert docs.missing == ["X-Api-Key", "X-Other"]
    assert docs.allow == ["search", "get_*"]
    assert docs.pause(0) is None and 9 <= docs.pause(1) <= 11
    assert (off.enabled, off.where) == (False, "https://mcp.example.org/mcp")
    assert mcp.load(None) == []

    fake = FakeMcp()
    docs.transport = httpx2.MockTransport(fake)

    async def scenario():
        docs.open()
        assert await docs.refresh()
        await docs.close()

    go(scenario())
    assert all(h["authorization"] == "Bearer abc" and "x-api-key" not in h
               for _, h, _ in fake.seen)

    invalid = {
        "sans url": {"x": {}},
        "url d'un autre schéma": {"x": {"url": "stdio://serveur"}},
        "nom de serveur": {"a.b": {"url": URL}},
        "en-tête réservé": {"x": {"url": URL, "headers": {
            "Mcp-Session-Id": "1"}}},
        "préfixe": {"x": {"url": URL, "prefix": "a b"}},
        "en-tête mal formé": {"x": {"url": URL, "headers": {"a b": "1"}}},
        "user-agent": {"x": {"url": URL, "headers": {"User-Agent": "moi"}}},
        "jeton du compte dans headers": {"x": {"url": URL, "per_account": True,
                                               "headers": {"authorization": "x"}}},
        "en-tête du jeton réservé": {"x": {"url": URL, "per_account": True,
                                           "account_header": "Host"}},
        "en-tête du jeton vide": {"x": {"url": URL, "account_header": ""}},
        "délai": {"x": {"url": URL, "timeout": "long"}},
    }
    for label, table in invalid.items():
        with pytest.raises(SystemExit):
            mcp.load(table)
        assert label


# ── dans le proxy : déclaration, délai, état ────────────────────────────

def test_declaration_connue_des_qu_un_serveur_est_configure(monkeypatch):
    """`mcp` et `mcp:<serveur>` sont des types de déclaration dès que la
    configuration liste un serveur — avant toute découverte : le client
    reçoit alors le refus du proxy, qui dit pourquoi, et non celui d'un
    backend. Sans serveur configuré, ces types ne sont pas ceux du proxy."""
    assert mcp.kinds() == frozenset() and "mcp" not in tools.kinds()
    fake = FakeMcp()
    server = serveur(fake)
    everywhere(monkeypatch, mcp, "SERVERS", [server])
    assert mcp.kinds() == tools.kinds() == {"mcp", "mcp:docs"}

    def requete(kind):
        return {"model": "essai/qwen", "tools": [{"type": kind}],
                "messages": [{"role": "user", "content": "x"}]}

    for kind in ("mcp", "mcp:docs"):
        assert chat_api.declares(requete(kind), tools.kinds())
        with pytest.raises(chat_api.Refused) as exc:
            chat_api.prepare(requete(kind), tools.Hosted(), tools.kinds())
        assert "pas encore joint" in str(exc.value)
    assert not chat_api.declares(requete("mcp:autre"), tools.kinds())

    async def scenario():
        await mcp.start([server])
        try:
            h = tools.Hosted()
            # Déclarés : tous, ceux d'un serveur, ou un seul.
            for kind in ("mcp", "mcp:docs", "docs_search"):
                payload = requete(kind)
                ctx = chat_api.prepare(payload, h, tools.kinds())
                assert list(ctx.hosted) == ["docs_search"], kind
                assert payload["tools"] == [h.by_name["docs_search"].spec(())]
            # D'office, par leur nom ([chat].always).
            payload = {"model": "essai/qwen", "messages": []}
            ctx = chat_api.prepare(payload, h, tools.kinds(),
                                   ("docs_search", "docs_absent"))
            assert list(ctx.hosted) == ["docs_search"]
            # … ou tous ceux d'un serveur, `mcp:<serveur>` ; `mcp` nu
            # n'est pas une forme de cette liste.
            for always, noms in ((["mcp:docs", "docs_search"], ["docs_search"]),
                                 (["mcp:autre", "mcp"], [])):
                everywhere(monkeypatch, chat_api, "ALWAYS", always)
                assert chat_api.offered(h.tools) == noms, always
            # Sans liaison : ni Responses, ni Anthropic.
            assert h.for_responses("mcp") == [] and h.for_server("mcp_1") is None
            ctx = responses_api.to_chat({"model": "m", "input": "x", "tools": [
                {"type": "mcp", "server_label": "docs"}]}, hosted=h)[1]
            assert not ctx.hosted
            assert not anthropic_api.Context({"tools": [
                {"type": "mcp_20260101", "name": "docs_search"}]}, h).hosted
            return mcp.status()
        finally:
            await mcp.stop()

    [etat] = go(scenario())
    assert etat == {"name": "docs", "url": URL, "enabled": True, "up": True,
                    "error": "", "protocol": "2026-07-28", "era": "modern",
                    "tools": ["docs_search"]}


def test_delai_propre_et_echec_de_l_outil_par_l_executeur(monkeypatch):
    """Par tools.Hosted : le délai est celui du SERVEUR (plus de quoi
    rendre son erreur), à la place de [tools].run_timeout ; `isError`
    sort avec le code `failed`, compté `error`."""
    fake = FakeMcp()
    fake.results["search"] = text("quota exceeded upstream", isError=True)
    lines = []
    monkeypatch.setattr(tools.stats, "record_tool", lambda *a: lines.append(a))
    monkeypatch.setattr(tools, "RUN_TIMEOUT", 0.001)

    async def scenario():
        server = serveur(fake, timeout=7)
        await mcp.start([server])
        try:
            tool = tools.Hosted().by_name["docs_search"]
            assert tool.timeout == 7 + mcp.GRACE and tool.max_calls is None
            return await appel("docs_search", {"q": "x"})
        finally:
            await mcp.stop()

    result = go(scenario())
    assert (result.error, result.text) == (
        "failed", "Error: quota exceeded upstream")
    assert [line[3] for line in lines] == ["error"]


# ── rechargement à chaud ────────────────────────────────────────────────

def test_rechargement_ajoute_modifie_retire_un_serveur(monkeypatch):
    """[tools.mcp] relu à chaud (SIGHUP, ou l'enregistrement de la page) :
    un serveur ajouté sert aussitôt ; modifié, il garde ses outils (même
    nom, même place) et sert depuis sa nouvelle adresse, l'appel en cours
    finissant sur l'ancienne ; un réglage commun le refait ; retiré, ses
    outils ne sont plus ni servis ni déclarables ; remis, ils reviennent ;
    un autre `prefix` les renomme ; une table invalide ne change rien."""
    first, second = FakeMcp(era="legacy"), FakeMcp()   # legacy : la fermeture se voit (DELETE)
    hold = {}           # un appel retenu chez `first` : entré, puis relâché

    async def route(request):
        if request.url.host != "mcp.test":
            return await second(request)
        if hold and b'"tools/call"' in request.content:
            hold["in"].set()
            await hold["gate"].wait()
        return await first(request)
    everywhere(monkeypatch, mcp, "TRANSPORT", httpx2.MockTransport(route))
    path = config.CONFIG_PATH
    base = open(path, encoding="utf-8").read()

    def write(extra=""):
        open(path, "w", encoding="utf-8").write(base + extra)

    async def relu(extra=""):
        write(extra)
        return await reload.areload(path)

    def noms():
        return [t.name for t in tools.enabled()]

    async def scenario():
        steps = []
        result = await relu(f'\n[tools.mcp.docs]\nurl = "{URL}"\n')
        await jusqua(lambda: noms() == ["docs_search"])
        steps.append(("tools.mcp" in result["applied"], "mcp:docs" in tools.kinds()))
        tool = tools.REGISTRY[0]

        hold.update({"in": asyncio.Event(), "gate": asyncio.Event()})
        pending = asyncio.create_task(appel("docs_search", {"q": "lent"}))
        await hold["in"].wait()
        await relu('\n[tools.mcp.docs]\nurl = "http://autre.test/mcp"\n')
        hold["gate"].set()
        steps.append((await pending).error)
        hold.clear()
        await jusqua(lambda: noms() == ["docs_search"])
        steps.append((await appel("docs_search", {"q": "x"})).error)
        steps.append(tools.REGISTRY == [tool])

        await relu('\n[tools.mcp]\ntimeout = 9\n[tools.mcp.docs]\n'
                   'url = "http://autre.test/mcp"\n')
        await jusqua(lambda: noms() == ["docs_search"])
        steps.append(tool.timeout)

        with pytest.raises(reload.ReloadError):
            await relu('\n[tools.mcp.docs]\nurl = "stdio://x"\n')
        steps.append(noms())

        await relu()
        steps.append((noms(), "docs_search" in tools.kinds(), "mcp:docs" in tools.kinds()))

        await relu(f'\n[tools.mcp.docs]\nurl = "{URL}"\n')
        await jusqua(lambda: noms() == ["docs_search"])
        steps.append(tools.REGISTRY == [tool])

        await relu(f'\n[tools.mcp.docs]\nurl = "{URL}"\nprefix = "kb"\n')
        await jusqua(lambda: noms() == ["kb_search"])
        steps.append((await appel("kb_search", {"q": "x"})).error)
        await mcp.stop()
        return steps

    try:
        steps = go(scenario())
    finally:
        write()
        reload.reload(path)
    assert steps == [(True, True), None, None, True, 9 + mcp.GRACE, ["docs_search"],
                     ([], False, False), True, None]
    assert second.methods().count("tools/call") == 1
    assert first.methods().count("tools/call") == 2      # le lent, puis kb_search
    order = [m for m, _, _ in first.seen if m in ("DELETE", "tools/call")]
    assert order[:2] == ["tools/call", "DELETE"], order   # fermé APRÈS l'appel lent


# ── l'assistant essaie un serveur avant de l'enregistrer ───────────────

def test_essayer_un_serveur_sans_rien_enregistrer(idp, monkeypatch):
    """Configuration → MCP, l'assistant : la liste des outils que le
    serveur donne avec ces réglages, ou l'erreur (dont « demande une
    clé ») ; rien n'est écrit ni publié. Un partagé se teste avec sa clé
    gardée (jamais renvoyée à la page) — sauf si l'adresse change
    d'origine. Un compte ordinaire n'essaie rien sans [user_mcp]."""
    fake = FakeMcp(defs=(SEARCH, READ))
    everywhere(monkeypatch, mcp, "TRANSPORT", httpx2.MockTransport(fake))
    alice, bob, _ = admin_and_user(idp)
    path = config.CONFIG_PATH
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f'\n[tools.mcp.docs]\nurl = "{URL}"\n'
                 f'headers = {{ Authorization = "Bearer s3cret" }}\n')
    before = open(path, encoding="utf-8").read()

    def essai(client, **body):
        return client.post("/ui/mcp/probe", json={"url": URL, **body})

    r = essai(alice, shared="docs", auth="common", header="Authorization")
    assert r.status_code == 200, r.text
    assert r.json() | {"tools": None} == {
        "ok": True, "needs_auth": False, "era": "modern", "protocol": mcp.MODERN,
        "server_name": "", "error": "", "tools": None}
    assert [t["name"] for t in r.json()["tools"]] == ["search", "page.read"]
    assert fake.seen[-1][1]["authorization"] == "Bearer s3cret"
    assert "s3cret" not in r.text
    # Autre origine : la clé gardée ne part pas.
    moved = essai(alice, url="http://ailleurs.test/mcp", shared="docs", auth="common",
                  header="Authorization")
    assert moved.status_code == 400

    fake.tokens = {"Bearer tok-a": [SEARCH]}
    sans = essai(alice, auth="account").json()
    avec = essai(alice, auth="account", key="tok-a").json()
    assert (sans["ok"], sans["needs_auth"], avec["ok"], [t["name"] for t in avec["tools"]]) \
        == (False, True, True, ["search"])
    fake.down = True
    assert "unreachable" in essai(alice).json()["error"]
    for label, body in {"url": {"url": "stdio://x"},
                        "en-tête": {"auth": "common", "header": "Host", "key": "k"},
                        "auth": {"auth": "oauth"}}.items():
        assert essai(alice, **body).status_code == 400, label
    assert essai(bob, shared="docs").status_code == 403
    assert essai(bob).status_code == 404                  # [user_mcp] inactif
    assert open(path, encoding="utf-8").read() == before
    assert tools.REGISTRY == [] and not mcp.find("docs")


def test_l_admin_ecrit_un_serveur_partage_depuis_l_onglet(idp, stats_db, monkeypatch):
    """« Pour tous les comptes » : la table [tools.mcp.<nom>] est écrite
    dans config.toml (ses autres clés gardées), rechargée et servie ; la
    page relit ses réglages sans la clé. Un compte ordinaire : 403 ; un
    fichier changé entre-temps : 409 ; retiré, le serveur n'est plus."""
    fake = FakeMcp(defs=(SEARCH,))
    everywhere(monkeypatch, mcp, "TRANSPORT", httpx2.MockTransport(fake))
    alice, bob, _ = admin_and_user(idp)
    path = config.CONFIG_PATH
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f'\n[tools.mcp.docs]\nurl = "{URL}"\ntimeout = 12\n')
    # Une seule boucle pour toutes les requêtes, comme le proxy : la veille
    # lancée par un rechargement est arrêtée par le suivant.
    with alice:
        base = alice.get("/ui/mcp").json()["base"]
        body = {"base": base, "url": URL, "auth": "common", "header": "Authorization",
                "key": "s3cret", "extra": {"X-Equipe": "bleue"}}
        assert bob.put("/ui/mcp/shared/docs", json=body).status_code == 403
        r = alice.put("/ui/mcp/shared/docs", json=body)
        assert r.status_code == 200, r.text
        written = open(path, encoding="utf-8").read()
        assert 'Authorization = "Bearer s3cret"' in written and "timeout = 12" in written
        assert mcp.find("docs") is not None
        seen = alice.get("/ui/mcp").json()
        entry = next(s for s in seen["shared"] if s["name"] == "docs")
        assert entry["settings"] | {"exclude": None} == {
            "url": URL, "auth": "common", "header": "Authorization", "extra": ["X-Equipe"],
            "account_help": "", "exclude": None, "enabled": True}
        assert "s3cret" not in alice.get("/ui/mcp").text + bob.get("/ui/mcp").text
        # La clé gardée : redonner la même adresse suffit.
        r = alice.put("/ui/mcp/shared/docs", json={**body, "base": seen["base"], "key": "",
                                                    "extra": {"X-Equipe": ""}})
        assert r.status_code == 200, r.text
        assert 'Authorization = "Bearer s3cret"' in open(path, encoding="utf-8").read()
        assert alice.put("/ui/mcp/shared/docs", json=body).status_code == 409     # base périmée
        r = alice.delete("/ui/mcp/shared/docs", params={"base": r.json()["base"]})
        assert r.status_code == 200, r.text
        assert "\n[tools.mcp.docs]" not in open(path, encoding="utf-8").read()
        assert mcp.find("docs") is None


def test_un_partage_modifie_garde_ses_valeurs_telles_qu_ecrites(idp, stats_db, monkeypatch):
    """Modifier un partagé sans redonner sa clé ni ses en-têtes (couper un
    outil pour tous) garde leurs valeurs telles qu'écrites : un « Basic … »
    n'est ni refusé ni préfixé, un ${VAR} reste un renvoi au .env. Un
    en-tête qui n'est pas une clé reste un en-tête supplémentaire."""
    fake = FakeMcp(defs=(SEARCH,))
    everywhere(monkeypatch, mcp, "TRANSPORT", httpx2.MockTransport(fake))
    alice, _, _ = admin_and_user(idp)
    path = config.CONFIG_PATH
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f'\n[tools.mcp.wiki]\nurl = "{URL}"\nheaders = {{ Authorization = '
                 f'"Basic YWJj", "X-Tenant" = "${{WIKI_TENANT}}" }}\n')
    with alice:
        assert alice.post("/ui/config/reload", json={}).status_code == 200
        seen = alice.get("/ui/mcp").json()
        entry = next(s for s in seen["shared"] if s["name"] == "wiki")
        assert (entry["settings"]["header"], entry["settings"]["extra"]) \
            == ("Authorization", ["X-Tenant"])
        r = alice.put("/ui/mcp/shared/wiki", json={
            "base": seen["base"], "url": URL, "auth": "common", "header": "Authorization",
            "key": "", "extra": {"X-Tenant": ""}, "exclude": ["search"]})
        assert r.status_code == 200, r.text
        written = open(path, encoding="utf-8").read()
        alice.delete("/ui/mcp/shared/wiki", params={"base": r.json()["base"]})
    wiki = written[written.index("[tools.mcp.wiki]"):]
    for line in ('Authorization = "Basic YWJj"', 'X-Tenant = "${WIKI_TENANT}"',
                 'exclude = ["search"]'):
        assert line in wiki, (line, wiki[:300])


# ── jeton par compte ────────────────────────────────────────────────────
# Un serveur `per_account` : chaque compte (ici, une clé du TOML et sa page)
# branche son jeton par Configuration → MCP, et ne voit que ce que le
# serveur liste pour ce jeton.

PRIVATE = dict(SEARCH, description="Search the private wiki of A.")


@pytest.fixture
def comptes(proxy, monkeypatch):
    """Trois comptes (sk-a, sk-b, sk-c), chacun sa page ; un serveur à
    jeton par compte qui donne à `tok-a` search (décrit pour A) et
    page.read, à `tok-b` search seul, et refuse tout autre jeton."""
    monkeypatch.setattr(tools, "Hosted", HOSTED)
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-a", "sk-b", "sk-c"])
    fake = FakeMcp()
    fake.tokens = {"Bearer tok-a": [PRIVATE, READ], "Bearer tok-b": [SEARCH]}
    server = serveur(fake, per_account=True, account_help="Jeton : Profil → Jetons.")
    everywhere(monkeypatch, mcp, "SERVERS", [server])
    server.open()
    proxy.fake, proxy.server, proxy.pages = fake, server, {}
    for key in ("sk-a", "sk-b", "sk-c"):
        page = TestClient(app.app)
        assert page.post("/ui/login", json={"key": key}).status_code == 200
        proxy.pages[key[-1]] = page
    return proxy


def outils(proxy, key) -> dict:
    """/v1/tools pour cette clé : nom → description."""
    r = proxy.client.get("/v1/tools", headers=bearer(key))
    return {t["name"]: t["description"] for t in r.json()["data"]}


def lance(proxy, key, name, args=None):
    return proxy.client.post(f"/v1/tools/{name}", json=args or {}, headers=bearer(key))


def test_chaque_compte_ses_outils_sa_description_et_son_jeton(comptes):
    """A et B branchent leur jeton : chacun voit la liste que le serveur
    lui donne (description comprise) et appelle avec SON jeton ; un outil
    que seul A voit n'existe pas pour B — même refus qu'un nom inconnu, et
    absent de ce que B peut déclarer ; C, sans jeton, ne voit rien."""
    pages, fake = comptes.pages, comptes.fake
    r = pages["a"].put("/ui/mcp/shared/docs/token", json={"token": "tok-a"})
    assert r.status_code == 200, r.text
    assert [t["name"] for t in r.json()["server"]["tools"]] == ["search", "page.read"]
    # « Bearer » collé par l'utilisateur : retiré, le proxy le pose.
    r = pages["b"].put("/ui/mcp/shared/docs/token", json={"token": "Bearer tok-b"})
    assert [t["name"] for t in r.json()["server"]["tools"]] == ["search"]

    assert outils(comptes, "sk-a") == {
        "docs_search": PRIVATE["description"], "docs_page_read": "Read a page"}
    assert outils(comptes, "sk-b") == {"docs_search": SEARCH["description"]}
    assert outils(comptes, "sk-c") == {}

    for key, token in (("sk-a", "Bearer tok-a"), ("sk-b", "Bearer tok-b")):
        r = lance(comptes, key, "docs_search", {"q": "x"})
        assert r.json()["is_error"] is False, (key, r.text)
        assert fake.seen[-1][1]["authorization"] == token, key

    hidden, unknown = (lance(comptes, "sk-b", n) for n in ("docs_page_read", "docs_absent"))
    assert hidden.status_code == unknown.status_code == 404
    assert hidden.json()["error"]["message"].replace("docs_page_read", "X") \
        == unknown.json()["error"]["message"].replace("docs_absent", "X")
    assert lance(comptes, "sk-c", "docs_search").status_code == 404
    for key, visible in (("sk-a", True), ("sk-b", False), ("sk-c", False)):
        fairshare.CLIENT.set(identity.owner(key))
        assert ("docs_page_read" in tools.kinds()) is visible, key
        assert {"mcp", "mcp:docs"} <= tools.kinds(), key
    # Déclarer le serveur sans y avoir de jeton : le refus dit où le poser.
    fairshare.CLIENT.set(identity.owner("sk-c"))
    with pytest.raises(chat_api.Refused) as exc:
        chat_api.prepare({"model": "essai/qwen", "tools": [{"type": "mcp:docs"}],
                          "messages": [{"role": "user", "content": "x"}]},
                         tools.Hosted(), tools.kinds())
    assert "Configuration → MCP" in str(exc.value)
    fairshare.CLIENT.set(None)
    assert pages["a"].get("/ui/session").json()["mcp"]["shared"] is True


def test_un_compte_ne_touche_pas_au_jeton_d_un_autre(comptes, caplog):
    """B ne voit pas le jeton de A, ne le coupe pas, ne le retire pas ; le
    jeton ne sort par aucune réponse ni par le journal."""
    pages = comptes.pages
    pages["a"].put("/ui/mcp/shared/docs/token", json={"token": "tok-a"})
    seen_by_b = pages["b"].get("/ui/mcp").json()["shared"]
    assert seen_by_b == [{
        "name": "docs", "configured": True, "connected": False, "auth": "account",
        "host": "mcp.test", "help": "Jeton : Profil → Jetons.",
        "header": "Authorization", "enabled": True, "tools": [], "up": None,
        "protocol": None, "created": None, "last_used": None, "last_error": ""}]
    assert pages["b"].patch("/ui/mcp/shared/docs/token", json={"disabled": ["search"]}).status_code == 404
    assert pages["b"].delete("/ui/mcp/shared/docs/token").json()["deleted"] is False
    own = pages["a"].get("/ui/mcp").json()["shared"][0]
    assert own["connected"] and all(t["enabled"] for t in own["tools"])
    assert lance(comptes, "sk-a", "docs_search", {"q": "x"}).json()["is_error"] is False
    shown = [pages["a"].get("/ui/mcp").text, comptes.client.get("/healthz").text,
             pages["a"].get("/ui/health").text, caplog.text]
    assert not any("tok-a" in text for text in shown)


def test_jeton_refuse_par_le_serveur_dit_au_compte_seul(comptes, caplog):
    """Un jeton que le serveur refuse : l'erreur est rendue au compte (sa
    page, le modèle), le jeton gardé ; les autres comptes sont servis."""
    pages = comptes.pages
    pages["a"].put("/ui/mcp/shared/docs/token", json={"token": "tok-a"})
    r = pages["c"].put("/ui/mcp/shared/docs/token", json={"token": "tok-perime"})
    entry = r.json()["server"]
    assert entry["connected"] and entry["tools"] == []
    assert "refused the token of this account" in entry["last_error"]
    assert outils(comptes, "sk-c") == {}
    assert lance(comptes, "sk-a", "docs_search", {"q": "x"}).json()["is_error"] is False
    assert "tok-perime" not in caplog.text + pages["c"].get("/ui/mcp").text


def test_jeton_invalide_refuse(comptes):
    for token in ("", "   ", "a b", "é", "x" * 4001, "a\x00b", "a\nb"):
        r = comptes.pages["a"].put("/ui/mcp/shared/docs/token", json={"token": token})
        assert r.status_code == 400, repr(token)
    assert comptes.pages["a"].put("/ui/mcp/shared/docs/token", content="tok-a").status_code == 415
    assert comptes.pages["a"].put("/ui/mcp/shared/autre/token", json={"token": "t"}).status_code == 404
    assert comptes.pages["a"].get("/ui/mcp").json()["shared"][0]["connected"] is False


def test_outil_coupe_puis_jeton_retire(comptes):
    """Un outil coupé par A disparaît pour A seul ; son jeton retiré, il ne
    voit plus rien du serveur."""
    comptes.fake.tokens["Bearer tok-b"] = [SEARCH, READ]
    pages = comptes.pages
    for who in ("a", "b"):
        pages[who].put("/ui/mcp/shared/docs/token", json={"token": f"tok-{who}"})
    r = pages["a"].patch("/ui/mcp/shared/docs/token", json={"disabled": ["page.read"]})
    assert [(t["name"], t["enabled"]) for t in r.json()["server"]["tools"]] \
        == [("search", True), ("page.read", False)]
    assert set(outils(comptes, "sk-a")) == {"docs_search"}
    assert lance(comptes, "sk-a", "docs_page_read").status_code == 404
    assert set(outils(comptes, "sk-b")) == {"docs_search", "docs_page_read"}
    assert pages["a"].delete("/ui/mcp/shared/docs/token").json()["deleted"] is True
    assert outils(comptes, "sk-a") == {}
    assert lance(comptes, "sk-a", "docs_search").status_code == 404


def test_compte_bloque_ne_voit_plus_rien(comptes):
    """Un compte bloqué : sa connexion est fermée (sa session close), ses
    outils ne sont plus ni listés ni appelables ; les autres restent
    servis."""
    comptes.fake.era = "legacy"
    comptes.fake.tokens["Bearer tok-b"] = [SEARCH]
    for who in ("a", "b"):
        comptes.pages[who].put("/ui/mcp/shared/docs/token", json={"token": f"tok-{who}"})
    go(mcp.forget_owner(identity.owner("sk-a")))
    deleted = [h["authorization"] for m, h, _ in comptes.fake.seen if m == "DELETE"]
    assert deleted == ["Bearer tok-a"]
    assert outils(comptes, "sk-a") == {}
    assert lance(comptes, "sk-a", "docs_search").status_code == 404
    assert lance(comptes, "sk-b", "docs_search", {"q": "x"}).json()["is_error"] is False


def test_session_heritee_propre_a_chaque_jeton_et_liens_bornes(comptes, monkeypatch):
    """Ère héritée : chaque jeton a sa session, jamais prêtée à un autre.
    Au-delà de MAX_LINKS, le lien le moins récent est fermé (sa session
    close) — le compte garde ses outils, son appel en rouvre un."""
    everywhere(monkeypatch, mcp, "MAX_LINKS", 1)
    fake = comptes.fake
    fake.era = "legacy"
    fake.tokens["Bearer tok-b"] = [SEARCH]
    pages = comptes.pages
    pages["a"].put("/ui/mcp/shared/docs/token", json={"token": "tok-a"})
    pages["b"].put("/ui/mcp/shared/docs/token", json={"token": "tok-b"})   # évince le lien de A
    deleted = [h for m, h, _ in fake.seen if m == "DELETE"]
    assert [h["authorization"] for h in deleted] == ["Bearer tok-a"]
    assert set(outils(comptes, "sk-a")) == {"docs_search", "docs_page_read"}
    assert lance(comptes, "sk-a", "docs_search", {"q": "x"}).json()["is_error"] is False
    sessions = {}
    for method, headers, _ in fake.seen:
        if method != "DELETE" and "mcp-session-id" in headers:
            sessions.setdefault(headers["mcp-session-id"], set()).add(
                headers["authorization"])
    assert len(sessions) >= 3 and all(len(who) == 1 for who in sessions.values())


def test_proxy_ouvert_un_seul_compte(comptes, monkeypatch):
    """Sans clé, la page et l'API sont le même client : le jeton posé par
    la page sert aux appels de l'API."""
    monkeypatch.setattr(auth, "PROXY_API_KEYS", [])
    page = TestClient(app.app)
    assert page.put("/ui/mcp/shared/docs/token", json={"token": "tok-b"}).status_code == 200
    assert set(outils(comptes, "")) == {"docs_search"}
    assert lance(comptes, "", "docs_search", {"q": "x"}).json()["is_error"] is False


# ── serveurs personnels ([user_mcp]) ────────────────────────────────────
# Chaque compte ajoute les siens (Configuration → MCP) : servis à lui seul,
# hors du registre global — deux comptes peuvent avoir chacun leur `docs`.

@pytest.fixture
def perso(comptes, monkeypatch):
    """Les comptes de `comptes`, [user_mcp] actif ; le faux serveur donne
    à la clé de A search (décrit pour A) et page.read, à celle de B
    search."""
    everywhere(monkeypatch, personal, "ENABLED", True)
    everywhere(monkeypatch, mcp, "TRANSPORT", httpx2.MockTransport(comptes.fake))
    monkeypatch.setattr(personal, "PERSONAL", {})
    go(personal.reconcile([]))                # aucun nom partagé pris
    everywhere(monkeypatch, mcp, "SERVERS", [])
    comptes.fake.tokens = {"Bearer sec-A-123": [PRIVATE, READ], "Bearer sec-B-456": [SEARCH]}
    return comptes


def ajoute(page, name="docs", key="sec-A-123", **more):
    return page.post("/ui/mcp/servers", json={"name": name, "url": URL,
                                               "header": "Authorization", "key": key,
                                               **more})


def test_chaque_compte_son_serveur_du_meme_nom(perso, caplog):
    """A et B ajoutent chacun un serveur `docs` : chacun voit et appelle
    SES outils, avec SA clé ; C ne voit rien. Les outils restent hors du
    registre global, et la clé ne sort par aucune réponse ni le journal."""
    pages, fake = perso.pages, perso.fake
    r = ajoute(pages["a"])
    assert r.status_code == 200, r.text
    mine = r.json()["server"]
    assert (mine["up"], [t["function"] for t in mine["tools"]], mine["host"]) \
        == (True, ["docs_search", "docs_page_read"], "mcp.test")
    assert ajoute(pages["b"], key="Bearer sec-B-456").status_code == 200

    assert outils(perso, "sk-a") == {"docs_search": PRIVATE["description"],
                                     "docs_page_read": "Read a page"}
    assert outils(perso, "sk-b") == {"docs_search": SEARCH["description"]}
    assert outils(perso, "sk-c") == {}
    for key, sent in (("sk-a", "Bearer sec-A-123"), ("sk-b", "Bearer sec-B-456")):
        r = lance(perso, key, "docs_search", {"q": "x"})
        assert r.json()["is_error"] is False, (key, r.text)
        assert fake.seen[-1][1]["authorization"] == sent, key
    assert lance(perso, "sk-b", "docs_page_read").status_code == 404
    assert lance(perso, "sk-c", "docs_search").status_code == 404
    assert tools.REGISTRY == []
    for key, kinds in (("sk-a", {"mcp", "mcp:docs", "docs_page_read"}),
                       ("sk-c", set())):
        fairshare.CLIENT.set(identity.owner(key))
        assert kinds <= tools.kinds() and ("docs_page_read" in tools.kinds()) is bool(kinds), key
    fairshare.CLIENT.set(None)
    assert pages["a"].get("/ui/health").json()["tools"]["user_mcp"] \
        == {"enabled": True, "servers": 2, "up": 2}
    listed = pages["a"].get("/ui/mcp").json()["personal"]
    assert [s["name"] for s in listed["servers"]] == ["docs"] and listed["enabled"]
    shown = [pages["a"].get("/ui/mcp").text, perso.client.get("/healthz").text,
             pages["a"].get("/ui/health").text, caplog.text]
    assert not any("sec-A-123" in t for t in shown)


def test_un_compte_ne_touche_pas_au_serveur_d_un_autre(perso):
    """B ne voit pas le serveur de A, ne le modifie, ne le coupe, ne le
    retire, ni ne l'essaie avec sa clé gardée : 404, comme un inconnu."""
    pages = perso.pages
    sid = ajoute(pages["a"]).json()["server"]["id"]
    assert pages["b"].get("/ui/mcp").json()["personal"]["servers"] == []
    for label, r in {
            "put": pages["b"].put(f"/ui/mcp/servers/{sid}",
                                  json={"name": "x", "url": URL}),
            "patch": pages["b"].patch(f"/ui/mcp/servers/{sid}", json={"disabled": []}),
            "probe": pages["b"].post("/ui/mcp/probe", json={
                "url": URL, "id": sid, "auth": "common", "header": "Authorization"}),
            "inconnu": pages["a"].put("/ui/mcp/servers/inconnu-0000000000",
                                      json={"name": "x", "url": URL})}.items():
        assert r.status_code == 404, label
    assert pages["b"].delete(f"/ui/mcp/servers/{sid}").status_code == 404
    assert set(outils(perso, "sk-a")) == {"docs_search", "docs_page_read"}


def test_serveur_personnel_modifie_coupe_retire(perso):
    """La clé gardée sert tant que l'adresse garde son origine (et doit
    être redonnée sinon) ; un outil coupé disparaît ; le serveur retiré,
    plus rien."""
    page = perso.pages["a"]
    sid = ajoute(page).json()["server"]["id"]
    r = page.put(f"/ui/mcp/servers/{sid}", json={"name": "wiki", "url": URL,
                                                 "header": "Authorization"})
    assert r.status_code == 200, r.text
    assert set(outils(perso, "sk-a")) == {"wiki_search", "wiki_page_read"}
    moved = page.put(f"/ui/mcp/servers/{sid}", json={
        "name": "wiki", "url": "http://ailleurs.test/mcp", "header": "Authorization"})
    assert moved.status_code == 400
    r = page.patch(f"/ui/mcp/servers/{sid}", json={"disabled": ["page.read"]})
    assert [(t["name"], t["enabled"]) for t in r.json()["server"]["tools"]] \
        == [("search", True), ("page.read", False)]
    assert set(outils(perso, "sk-a")) == {"wiki_search"}
    assert lance(perso, "sk-a", "wiki_page_read").status_code == 404
    assert page.delete(f"/ui/mcp/servers/{sid}").json()["deleted"] is True
    assert outils(perso, "sk-a") == {}


def test_serveurs_personnels_inactifs_par_defaut(perso, monkeypatch):
    everywhere(monkeypatch, personal, "ENABLED", False)
    page = perso.pages["a"]
    assert ajoute(page).status_code == 404
    assert page.get("/ui/mcp").json()["personal"]["enabled"] is False
    assert page.get("/ui/session").json()["mcp"]["personal"] is False


def test_noms_pris_bornes_et_valeurs_refusees(perso, monkeypatch):
    """Un nom de serveur partagé, ou déjà pris par le compte : 409 ; un
    partagé ajouté après coup bloque l'homonyme personnel ; un outil au
    nom d'un outil du proxy est écarté ; au-delà de max_per_user : 413 ;
    en-tête ou valeur invalide : 400."""
    page = perso.pages["a"]
    assert ajoute(page).status_code == 200
    assert ajoute(page, name="DOCS").status_code == 409
    everywhere(monkeypatch, mcp, "SERVERS", [serveur(perso.fake, "Partage")])
    assert ajoute(page, name="partage").status_code == 409
    go(personal.reconcile(["Docs"]))
    assert outils(perso, "sk-a") == {}
    go(personal.reconcile([]))
    assert set(outils(perso, "sk-a")) == {"docs_search", "docs_page_read"}

    tools.REGISTRY.append(web_search.TOOL)
    r = ajoute(page, name="web")
    assert [t["function"] for t in r.json()["server"]["tools"]] == ["web_page_read"]
    tools.REGISTRY.remove(web_search.TOOL)

    for label, body in {"en-tête": {"header": "Host"},
                        "mcp-": {"header": "Mcp-Session-Id"},
                        "extra": {"extra": {"X-A": "ok\nX-B: injecté"}},
                        "doublon": {"extra": {"authorization": "x"}},
                        "nom": {"name": "a b"},
                        "url": {"url": "ftp://x"},
                        "identifiants": {"url": "http://u:p@mcp.test/mcp"}}.items():
        r = ajoute(page, **{"name": "autre", **body})
        assert r.status_code == 400, (label, r.text)
    everywhere(monkeypatch, mcp_servers, "MAX_PER_USER", 2)
    assert ajoute(page, name="trop").status_code == 413


def test_droits_d_une_cle_et_compte_bloque(perso):
    """Une clé restreinte à `mcp:docs` voit le serveur personnel `docs`,
    pas un autre ; un compte bloqué perd ses serveurs chargés."""
    page = perso.pages["a"]
    ajoute(page)
    ajoute(page, name="wiki")
    fairshare.CLIENT.set(identity.owner("sk-a"))
    token = tools.GRANTED.set(frozenset({"mcp:docs"}))
    try:
        names = {t.name for t in tools.enabled()}
    finally:
        tools.GRANTED.reset(token)
        fairshare.CLIENT.set(None)
    assert names == {"docs_search", "docs_page_read"}
    go(mcp.forget_owner(identity.owner("sk-a")))
    assert outils(perso, "sk-a") == {}
    assert lance(perso, "sk-a", "docs_search").status_code == 404


def test_le_catalogue_d_une_cle_suit_son_titulaire(idp, monkeypatch):
    """Les droits d'une clé proposent les serveurs personnels de SON
    titulaire : Bob voit son `docs` ; l'admin qui modifie la clé de Bob
    aussi, et pas dans son propre catalogue ; Bob ne lit pas le catalogue
    d'une clé d'Alice (404)."""
    fake = FakeMcp(defs=(SEARCH,))
    everywhere(monkeypatch, mcp, "TRANSPORT", httpx2.MockTransport(fake))
    everywhere(monkeypatch, personal, "ENABLED", True)
    monkeypatch.setattr(personal, "PERSONAL", {})
    alice, bob, _ = admin_and_user(idp)
    assert bob.post("/ui/mcp/servers", json={"name": "docs", "url": URL}).status_code == 200
    bob_key = bob.post("/ui/keys", json={"label": "b"}).json()["id"]
    alice_key = alice.post("/ui/keys", json={"label": "a"}).json()["id"]

    def personnels(client, key=None):
        r = client.get("/ui/keys/tools", params={"key": key} if key else None)
        assert r.status_code == 200, r.text
        return [d["name"] for d in r.json()["data"] if d.get("personal")]

    assert personnels(bob) == personnels(bob, bob_key) == ["mcp:docs"]
    assert personnels(alice, bob_key) == ["mcp:docs"]
    assert personnels(alice) == personnels(alice, alice_key) == []
    assert bob.get("/ui/keys/tools", params={"key": alice_key}).status_code == 404
    assert bob.get("/ui/keys/tools", params={"key": "inconnue"}).status_code == 404
