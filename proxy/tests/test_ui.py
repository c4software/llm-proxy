"""Les routes de la page /ui autour du chat : l'entrée par clé
(/ui/login, /ui/logout, /ui/session), les statistiques de la seule clé
connectée, et le chat lui-même (/ui/chat/completions, [ui].chat) — par
la fixture `proxy` de conftest.py. Aucun réseau."""

import base64
import json
import os

from fastapi.testclient import TestClient

from fakes import KEY, chat, everywhere, login
from fakes import (ANSWER_TURN, FakeUpstream, chunk, search_then_answer,
                   stream, tool_call)
from llm_proxy.core import identity
from llm_proxy.access import auth
from llm_proxy.upstream import catalog, relaying
from llm_proxy.ui import compaction, dashboard, page_tools, usage_api
from llm_proxy.surfaces import chat_api as C
from llm_proxy.upstream import backends
from llm_proxy.storage import conversations, stats
from llm_proxy.access import oidc
from llm_proxy import app as A
from llm_proxy import prompts, tools

JSON = {"content-type": "application/json"}


def blocks(raw: bytes) -> list[dict]:
    return [json.loads(line[6:]) for line in raw.decode().split("\n\n")
            if line.startswith("data: ") and line != "data: [DONE]"]


def test_page_opens_without_key_and_session_asks_for_one(ui):
    """La page et ses fichiers se servent sans clé (c'est elle qui la
    demande) ; ce qu'elle lit, non."""
    assert ui.client.get("/ui").status_code == 200
    assert ui.client.get("/ui/static/assets/index-abc123.css").status_code == 200
    assert ui.client.get("/ui/session").status_code == 401
    assert ui.client.get("/ui/usage?start_time=0").status_code == 401


def test_the_host_header_never_decides_what_opens_without_a_key(ui):
    """Starlette recompose `request.url` avec l'en-tête Host : « h/healthz? »
    y passe pour le chemin. Les droits se lisent sur le chemin routé."""
    doors = ("healthz", "ui", "ui/static/x", "local-ai/models.json", "v1/files/a/b", "hooks/abc", "share/abc")
    for door in doors:
        for end in ("?", "#"):
            host = {"host": f"h/{door}{end}"}
            for method, path, body in (("GET", "/v1/models", None), ("GET", "/ui/config", None),
                                       ("GET", "/ui/conversations", None), ("POST", "/ui/config/reload", {}),
                                       ("POST", "/v1/chat/completions", {"model": "essai/m", "messages": []})):
                r = ui.client.request(method, path, json=body, headers=host)
                assert r.status_code == 401, (door + end, method, path)
    assert ui.sent == []


def test_page_refuses_framing_and_sniffing_without_a_csp(ui):
    """Les en-têtes de sécurité de la page — et pas de CSP : les cadres
    srcdoc (artifacts, bacs) en hériteraient (dashboard/page.py)."""
    r = ui.client.get("/ui")
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "same-origin"
    assert "content-security-policy" not in r.headers
    # L'application n'est servie que là, avec ses en-têtes : pas sous
    # /ui/static (le index.html du build), où elle serait encadrable.
    for path in ("/ui/static/index.html", "/ui/static/assets/%2e%2e/index.html", "/ui/static/share/share.html"):
        assert ui.client.get(path).status_code == 404, path


def test_unchanged_static_file_is_revalidated_without_its_content(ui):
    """Un fichier sans empreinte dans son nom (icônes, manifeste, runtimes
    WASM) : son ETag inchangé rend 304, vide."""
    r = ui.client.get("/ui/static/icon.svg")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    again = ui.client.get("/ui/static/icon.svg",
                          headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and not again.content
    assert ui.client.get("/ui/static/icon.svg",
                         headers={"If-None-Match": '"autre"'}).status_code == 200


def test_a_range_request_gets_its_range_even_when_revalidated(page_build):
    """L'image de la VM Linux est lue par plages (docs/linux.md) : une
    requête Range rend 206 et la plage, même avec l'ETag en cache — un 304
    ferait rendre au navigateur la réponse entière, sans plage."""
    image = page_build.parent / "vendor" / "linux.erofs"
    image.write_bytes(bytes(range(256)) * 16)
    c = TestClient(A.app)
    etag = c.get("/ui/static/vendor/linux.erofs").headers["etag"]
    for headers in ({"Range": "bytes=16-31"}, {"Range": "bytes=16-31", "If-None-Match": etag}):
        r = c.get("/ui/static/vendor/linux.erofs", headers=headers)
        assert r.status_code == 206, headers
        assert r.content == bytes(range(16, 32)), headers
        assert r.headers["content-range"] == "bytes 16-31/4096", headers


def test_a_new_build_of_the_same_file_keeps_what_the_browser_has(page_build):
    """L'image du proxy est reconstruite à chaque version, ses fichiers
    redatés. Un contenu inchangé garde son ETag : le navigateur, qui revalide
    ses plages (If-Range), reçoit la plage, pas le fichier entier — la VM
    Linux ne démarrait pas après une mise à jour. Un contenu changé en change."""
    image = page_build.parent / "vendor" / "linux" / "linux.erofs"
    image.parent.mkdir()
    image.write_bytes(b"a" * 4096)
    c, url = TestClient(A.app), "/ui/static/vendor/@db5a66eba01e/linux/linux.erofs"
    etag = c.get(url).headers["etag"]
    assert c.get("/ui/static/vendor/linux/linux.erofs").headers["etag"] == etag
    ranged = {"Range": "bytes=0-15", "If-Range": etag}
    os.utime(image, (1, 1))
    assert c.get(url, headers=ranged).status_code == 206
    image.write_bytes(b"b" * 4096)
    r = c.get(url, headers=ranged)
    assert r.status_code == 200 and r.headers["etag"] != etag


def test_the_page_is_the_build_and_its_assets_are_kept_a_year(page_build):
    """La page est le index.html du build, tel quel, jamais gardée : c'est
    elle qui porte les noms à empreinte de ses fichiers (Vite), gardés un an.
    Les runtimes de vendor/ sont servis à part ; rien hors des deux."""
    (page_build.parent / "secret.txt").write_text("non", encoding="utf-8")
    c = TestClient(A.app)
    r = c.get("/ui")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert r.text == (page_build / "index.html").read_text(encoding="utf-8")
    got = c.get("/ui/static/assets/index-abc123.js")
    assert got.status_code == 200 and "immutable" in got.headers["cache-control"]
    vendor = c.get("/ui/static/vendor/versions.json")
    assert vendor.status_code == 200 and vendor.headers["cache-control"] == "no-cache"
    # Gardé un an : ce qui est VRAIMENT sous assets/, pas ce que dit le chemin.
    icon = c.get("/ui/static/assets/%2e%2e/icon.svg")
    assert icon.status_code == 200 and icon.headers["cache-control"] == "no-cache"
    for path in ("/ui/static/..%2Fsecret.txt", "/ui/static/vendor/..%2Fsecret.txt",
                 "/ui/static/vendor/@db5a66eba01e/..%2Fsecret.txt", "/ui/static/assets/absent.js"):
        assert c.get(path).status_code == 404, path


def test_without_a_build_the_page_says_how_to_build_it(page_build):
    """Installé depuis les sources sans `npm run build` : /ui le dit (503),
    au lieu d'une page vide."""
    (page_build / "index.html").unlink()
    r = TestClient(A.app).get("/ui")
    assert r.status_code == 503 and "npm run build" in r.text
    assert r.headers["cache-control"] == "no-cache"


def test_installable_app_is_served_without_key(ui):
    """Manifeste, icônes et service worker : servis sans clé (le navigateur
    les demande sans cookie), le service worker avec la portée de /ui."""
    r = ui.client.get("/ui/static/manifest.webmanifest")
    assert r.status_code == 200 and r.json()["start_url"] == "/ui"
    assert "manifest+json" in r.headers["content-type"]
    assert ui.client.get("/ui/static/icon-192.png").status_code == 200
    r = ui.client.get("/ui/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert r.headers["service-worker-allowed"] == "/ui"


def test_login_checks_the_key_and_sets_the_cookie(ui):
    r = login(ui, "sk-mallory")
    assert r.status_code == 401 and oidc.SESSION_COOKIE not in r.cookies
    r = login(ui)
    assert r.status_code == 200
    # Une session signée, qui ne porte pas la clé (pas même encodée).
    cookie = r.cookies[oidc.SESSION_COOKIE]
    assert KEY not in cookie and KEY not in base64.b64decode(
        cookie.split(".")[0] + "==").decode("latin-1")
    session = ui.client.get("/ui/session").json()
    assert session["auth_required"] is True
    assert session["client"] == identity.owner(KEY)[:8]
    assert session["chat"]["enabled"] is True
    ui.client.post("/ui/logout", json={})
    assert ui.client.get("/ui/session").status_code == 401


def test_auth_cookie_header_and_revocation(ui, monkeypatch):
    """La clé ne passe jamais par l'URL, l'ancien cookie est ignoré puis
    effacé, un en-tête Bearer reste accepté, et retirer la clé du TOML
    ferme aussitôt la session."""
    r = ui.client.get(f"/ui?key={KEY}")
    assert r.status_code == 200 and not r.cookies
    assert ui.client.get(f"/ui/session?key={KEY}").status_code == 401

    ui.client.cookies.set(auth.LEGACY_COOKIE, KEY)
    assert ui.client.get("/ui/session").status_code == 401
    r = login(ui)
    assert 'proxy_key=""' in r.headers.get("set-cookie", "")
    assert ui.client.get("/ui/session").status_code == 200

    assert ui.client.get("/ui/session", headers={"authorization": f"Bearer {KEY}"}).status_code == 200
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-bob"])
    assert ui.client.get("/ui/session").status_code == 401


def test_writing_routes_want_a_json_body(ui):
    """Un formulaire d'une page tierce ne passe pas : ni l'entrée, ni le
    chat."""
    r = ui.client.post("/ui/login", content=f"key={KEY}",
                       headers={"content-type":
                                "application/x-www-form-urlencoded"})
    assert r.status_code == 415
    login(ui)
    for route in ("/ui/chat/completions", "/ui/chat/compact", "/ui/chat/system"):
        r = ui.client.post(route, content="{}", headers={"content-type": "text/plain"})
        assert r.status_code == 415 and not ui.sent, route


def test_chat_is_closed_unless_enabled(ui, monkeypatch):
    login(ui)
    everywhere(monkeypatch, dashboard, "UI_CHAT", False)
    # La borne des fichiers gardés vient du proxy, pas d'une constante de la page.
    monkeypatch.setattr(conversations, "MAX_ASSET_BYTES", 1234)
    assert chat(ui).status_code == 404
    for route in ("/ui/chat/compact", "/ui/chat/system"):
        assert ui.client.post(route, json={"history": page_history([])}).status_code == 404, route
    assert ui.client.get("/ui/session").json()["chat"] == {
        "enabled": False, "model": None, "max_rounds": 50, "stream_detach_timeout": 600,
        "asset_max_bytes": 1234, "compact": compaction.settings(),
        "hosted_tools": False, "tools": [], "always": [],
        "image_sizes": ["512x512", "768x768", "1024x1024"],
        "image_size": "512x512", "image_steps": {}, "image_loras": {}, "image_upscale": None, "page": page_tools.declarations(),
        "prompts": prompts.for_page(), "linux_relay": False}
    assert not ui.sent


def test_chat_counts_to_the_connected_key(ui):
    """Les requêtes du chat sont celles de la personne connectée — et
    celles de l'API, de la clé de leur en-tête."""
    login(ui)
    ui.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    assert chat(ui).status_code == 200
    ui.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    ui.client.post("/v1/chat/completions",
                   json={"model": "essai/qwen", "messages": []},
                   headers={"Authorization": "Bearer sk-bob"})
    assert ui.clients == [identity.owner(KEY), identity.owner("sk-bob")]


def test_chat_announces_hosted_tool_runs(ui):
    """Le chat de la page reçoit `x_hosted_tool` (lancé, puis fini, avec
    le début du résultat) ; un client de l'API, jamais."""
    login(ui)
    ui.replies = search_then_answer()
    r = chat(ui, tools=[{"type": "web_search"}])
    events = [c["delta"]["x_hosted_tool"] for d in blocks(r.content)
              for c in d["choices"] if "x_hosted_tool" in c["delta"]]
    assert [e["status"] for e in events] == ["running", "done"]
    assert events[0]["name"] == events[1]["name"] == "web_search"
    assert events[1]["chars"] > 0 and events[1]["preview"]
    # Ce que le dernier tour relit sans que la page l'ait : le tour de
    # recherche (son appel, son résultat).
    hidden = [c["delta"]["x_hidden"] for d in blocks(r.content)
              for c in d["choices"] if "x_hidden" in c["delta"]]
    assert len(hidden) == 1 and hidden[0]["chars"] >= events[1]["chars"]
    ui.replies = search_then_answer()
    r = ui.client.post("/v1/chat/completions",
                       json={"model": "essai/qwen", "stream": True,
                             "tools": [{"type": "web_search"}],
                             "messages": [{"role": "user", "content": "?"}]},
                       headers={"Authorization": f"Bearer {KEY}"})
    assert b"x_hosted_tool" not in r.content and b"x_hidden" not in r.content


def test_chat_gives_the_page_its_known_sites_with_its_calls(ui):
    """Une réponse qui rend des appels à la page (un programme du Code Mode)
    lui donne les sites connus de la conversation (`x_known_sites`) : ceux
    de ses messages, et ceux de la recherche faite par le proxy dans cette
    réponse, que la page n'a jamais vue. Sans appel à rendre, ou pour un
    client de l'API, rien."""
    login(ui)
    handback = (tool_call(0, "c_p", "run_tools_program", "{}"), chunk(finish="tool_calls"))
    program = {"type": "function", "function": {"name": "run_tools_program",
                                                "parameters": {"type": "object", "properties": {}}}}

    def known(r):
        return [c["delta"]["x_known_sites"] for d in blocks(r.content)
                for c in d["choices"] if "x_known_sites" in c["delta"]]

    # Un tour précédent : la sortie d'un bac de la page, écrite par le
    # modèle, cite un site — il ne devient pas connu.
    bac = [{"role": "user", "content": "Compare avec lemonde.fr"},
           {"role": "assistant", "content": None, "tool_calls": [{"id": "j", "type": "function",
            "function": {"name": "run_javascript", "arguments": "{}"}}]},
           {"role": "tool", "tool_call_id": "j", "content": "Résultat : https://ecrit-par-le-code.exemple/"}]
    ui.replies = [search_then_answer()[0], FakeUpstream(stream(*handback))]
    r = chat(ui, tools=[{"type": "web_search"}, program], messages=bac)
    (sites,) = known(r)
    assert {"lemonde.fr", "example.org"} <= set(sites), sites
    assert "ecrit-par-le-code.exemple" not in sites
    ui.replies = search_then_answer()
    assert known(chat(ui, tools=[{"type": "web_search"}, program])) == []
    ui.replies = [search_then_answer()[0], FakeUpstream(stream(*handback))]
    r = ui.client.post("/v1/chat/completions",
                       json={"model": "essai/qwen", "stream": True,
                             "tools": [{"type": "web_search"}, program],
                             "messages": [{"role": "user", "content": "?"}]},
                       headers={"Authorization": f"Bearer {KEY}"})
    assert b"x_known_sites" not in r.content


def test_chat_offers_one_switch_per_mcp_server(ui, monkeypatch):
    """Les outils d'un serveur MCP se déclarent ensemble (`mcp:<serveur>`) :
    un seul interrupteur pour eux, un par type pour les autres."""
    from types import SimpleNamespace as T

    def tool(name, kinds, guidance=""):
        # Sa fonction dit avec qui elle est présentée : son groupe.
        return T(name=name, kinds=kinds, guidance=guidance,
                 spec=lambda present: {"name": name, "with": sorted(present)})
    found = [tool("web_search", ("web_search",)),
             tool("web_fetch", ("web_search",)),
             tool("issues", ("issues", "mcp:github", "mcp"), "Issues first."),
             tool("pulls", ("pulls", "mcp:github", "mcp"), "Then pulls.")]
    monkeypatch.setattr(tools, "Hosted", lambda **kw: T(tools=found))
    login(ui)
    web = ["web_fetch", "web_search"]
    github = ["issues", "pulls"]
    assert ui.client.get("/ui/session").json()["chat"]["tools"] == [
        {"type": "web_search", "tools": ["web_search", "web_fetch"],
         "specs": [{"name": "web_search", "with": web}, {"name": "web_fetch", "with": web}],
         "guidance": ""},
        {"type": "mcp:github", "tools": ["issues", "pulls"],
         "specs": [{"name": "issues", "with": github}, {"name": "pulls", "with": github}],
         "guidance": "Issues first.\n\nThen pulls."}]


def test_models_for_chat_or_the_whole_catalogue(ui, monkeypatch):
    """/ui/models : les modèles de conversation ; `?all=1` : tout le
    catalogue, chacun avec son type (le générateur de configuration)."""
    async def merged(request):
        return [{"id": "essai/qwen", "max_context_length": 262144},
                {"id": "essai/whisper"},
                # Le type du catalogue fait foi : un modèle d'image n'est
                # pas proposé au chat.
                {"id": "essai/Qwen-Image-2.1", "type": "text-to-image"}]
    monkeypatch.setattr(catalog, "merged_models", merged)
    monkeypatch.setitem(backends.BACKENDS["essai"].model_types, "whisper",
                        "automatic-speech-recognition")
    login(ui)
    ids = lambda q: [m["id"] for m in ui.client.get("/ui/models" + q).json()["data"]]
    assert ids("") == ["essai/qwen"]
    assert ids("?all=1") == ["essai/qwen", "essai/whisper", "essai/Qwen-Image-2.1"]
    # Le chat demande aussi les modèles d'images, qu'il fait générer.
    assert ids("?images=1") == ["essai/qwen", "essai/Qwen-Image-2.1"]
    assert [m["image"] for m in ui.client.get("/ui/models?images=1")
            .json()["data"]] == [False, True]
    # La fenêtre de contexte, quand le catalogue la dit (Codex la reçoit).
    assert [m["context"] for m in ui.client.get("/ui/models?all=1")
            .json()["data"]] == [262144, None, None]
    # Les niveaux de réflexion que déclare le backend (model_efforts), par
    # motif, casse ignorée ; None : non dits.
    monkeypatch.setattr(backends.BACKENDS["essai"], "model_efforts",
                        {"qwen-image*": ["none"], "qwen*": ["none", "low", "xhigh"]})
    assert [m["efforts"] for m in ui.client.get("/ui/models?all=1").json()["data"]] \
        == [["none", "low", "xhigh"], None, ["none"]]
    # La vitesse de génération mesurée ; None : pas de mesure.
    monkeypatch.setattr(stats, "decode_speeds", lambda keys=None: {"essai/qwen": 45.26})
    catalog.forget()
    assert [m["speed"] for m in ui.client.get("/ui/models?all=1").json()["data"]] \
        == [45.3, None, None]


def test_chat_generates_an_image_with_an_image_model(ui, monkeypatch):
    """/ui/images/generations : /v1/images/generations sous le cookie,
    préfixe retiré, réponse relayée telle quelle ; fermée sans clé,
    chat fermé, ou sans corps JSON."""
    body = {"model": "essai/flux", "prompt": "un phare", "size": "512x512"}
    assert ui.client.post("/ui/images/generations", json=body).status_code == 401
    login(ui)
    image = {"data": [{"b64_json": "iVBORw0KGgo="}]}
    ui.replies = [FakeUpstream(json.dumps(image).encode())]
    r = ui.client.post("/ui/images/generations", json=body)
    assert r.status_code == 200 and r.json() == image
    assert ui.sent[-1] == {**body, "model": "flux"}
    assert ui.clients == [identity.owner(KEY)]
    assert ui.client.post("/ui/images/generations", content="{}").status_code == 415
    everywhere(monkeypatch, dashboard, "UI_CHAT", False)
    assert ui.client.post("/ui/images/generations", json=body).status_code == 404


def test_chat_speaks_through_the_proxy(ui, monkeypatch):
    """/ui/audio/speech : /v1/audio/speech sous le cookie, préfixe retiré,
    l'audio relayé tel quel ; fermée sans clé et chat fermé."""
    body = {"model": "essai/tts", "input": "Bonjour", "voice": "serena", "response_format": "wav"}
    assert ui.client.post("/ui/audio/speech", json=body).status_code == 401
    login(ui)
    ui.replies = [FakeUpstream(b"RIFF....WAVE", content_type="audio/wav")]
    r = ui.client.post("/ui/audio/speech", json=body)
    assert r.status_code == 200 and r.content == b"RIFF....WAVE"
    assert ui.sent[-1] == {**body, "model": "tts"}
    assert ui.client.post("/ui/audio/speech", content="{}").status_code == 415
    everywhere(monkeypatch, dashboard, "UI_CHAT", False)
    assert ui.client.post("/ui/audio/speech", json=body).status_code == 404
    assert ui.client.get("/ui/audio/voices?model=essai/tts").status_code == 404


def test_chat_passes_the_reasoning_level_through(ui):
    """Le niveau de réflexion du chat arrive au backend à gabarit
    (llama.cpp, vLLM : `chat_template`) tel quel, avec ou sans outil
    hébergé : `reasoning_effort`, ou `chat_template_kwargs.enable_thinking`
    pour la couper."""
    login(ui)
    for extra in ({"reasoning_effort": "high"},
                  {"chat_template_kwargs": {"enable_thinking": False}},
                  {"reasoning_effort": "low", "tools": [{"type": "web_search"}]}):
        ui.replies = [FakeUpstream(stream(*ANSWER_TURN))]
        assert chat(ui, **extra).status_code == 200
        sent = ui.sent[-1]
        for key in ("reasoning_effort", "chat_template_kwargs"):
            assert sent.get(key) == extra.get(key), (key, extra)


def test_chat_ignores_always(ui, monkeypatch):
    """Les interrupteurs de la page font foi : [chat].always ne s'ajoute
    pas à une requête qui ne déclare rien."""
    login(ui)
    everywhere(monkeypatch, C, "ALWAYS", ["web_search"])
    ui.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    chat(ui)
    assert "tools" not in ui.sent[-1]


def page_history(messages, upto=None, **conv) -> dict:
    """L'échange tel que la page l'envoie (api.js history)."""
    return {"conversation": {"system": "", **conv, "messages": messages},
            "upto": len(messages) if upto is None else upto, "guidance": ""}


def test_chat_builds_the_exchange_from_the_page_history(ui, monkeypatch, tmp_path):
    """La page envoie sa conversation (`x_history`) : le proxy en fait les
    messages — les images du compte connecté lues dans sa base — et y met
    ses réglages ; /ui/chat/system en rend le prompt système. Un
    historique mal formé : 400, rien n'est envoyé."""
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    login(ui)
    mine = conversations.add_asset(identity.owner(KEY), "c" * 16, "a.png",
                                   b"\x89PNG\r\n\x1a\n" + b"\0" * 32)["url"]
    history = page_history([{"role": "user", "content": "vois",
                             "attachments": [{"kind": "image", "data": mine}]}],
                           system="S", temperature=0.3, reasoning="none")
    ui.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    r = ui.client.post("/ui/chat/completions", json={"model": "essai/qwen", "stream": True,
                                                     "x_history": history})
    assert r.status_code == 200
    sent = ui.sent[-1]
    assert "x_history" not in sent
    assert sent["messages"][0] == {"role": "system", "content": "S"}
    [text, image] = sent["messages"][1]["content"]
    assert text == {"type": "text", "text": "vois"}
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    assert sent["temperature"] == 0.3 and sent["chat_template_kwargs"] == {"enable_thinking": False}
    for asked, system in ((history, "S"), (page_history([]), "")):
        r = ui.client.post("/ui/chat/system", json={"history": asked})
        assert r.status_code == 200 and r.json() == {"system": system}
    count = len(ui.sent)
    for route, body in (("/ui/chat/completions", {"model": "essai/qwen", "x_history": {"upto": 0}}),
                        ("/ui/chat/system", {"history": page_history([], 1)})):
        assert ui.client.post(route, json=body).status_code == 400, (route, body)
    assert len(ui.sent) == count


def test_chat_compact_builds_the_summary_request_and_calls_nothing(ui):
    """La demande de résumé vient du proxy : l'échange, puis la consigne
    (accolée à un dernier message de l'utilisateur), la priorité donnée ;
    allégée (`light`), chaque message coupé en son milieu et les images
    retirées. Aucun modèle n'est appelé ; un corps mal formé : 400."""
    login(ui)
    ask = prompts.text("compact.instruction")
    focus = "\n\n" + prompts.text("compact.focus", focus="les chiffres")
    turns = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "r"}]
    r = ui.client.post("/ui/chat/compact", json={"history": page_history(turns, system="S"),
                                                 "focus": " les chiffres "})
    assert r.status_code == 200
    assert r.json()["messages"] == [{"role": "system", "content": "S"}, *turns,
                                    {"role": "user", "content": ask + focus}]
    r = ui.client.post("/ui/chat/compact", json={"history": page_history(turns, 1)})
    assert r.json()["messages"][-1] == {"role": "user", "content": "q\n\n---\n\n" + ask}
    long = "a" * 3000 + "b" * 4000 + "c" * 3000
    heavy = [{"role": "user", "content": "vois",
              "attachments": [{"kind": "image", "data": "data:image/png;base64,AA"}]},
             {"role": "assistant", "content": "", "final": long, "steps": [{"content": "", "calls": [
                 {"id": "c1", "name": "run_js", "arguments": "{}", "result": long}]}]},
             {"role": "user", "content": "q"}]
    light = ui.client.post("/ui/chat/compact", json={"history": page_history(heavy, system=long),
                                                     "light": True}).json()["messages"]
    assert light[1]["content"] == "vois " + prompts.text("compact.image_removed")
    # Gardés : 6 000 caractères du prompt système, 600 d'un résultat
    # d'outil, 2 500 d'un message — 60 % au début, 40 % à la fin.
    for m, (head, tail) in zip((light[0], light[3], light[4]), ((3600, 2400), (360, 240), (1500, 1000))):
        assert m["content"] == (long[:head] + "\n" + prompts.text(
            "compact.clipped", count=len(long) - head - tail) + "\n" + long[-tail:]), m["role"]
    for bad in ({}, {"history": "x"}, {"history": page_history(["x"])},
                {"history": page_history([]), "focus": 3},
                {"history": page_history([]), "light": "oui"}):
        assert ui.client.post("/ui/chat/compact", json=bad).status_code == 400, bad
    assert not ui.sent


def test_compaction_recognizes_a_context_overflow():
    """L'erreur « contexte trop long » des backends courants, et pas une autre."""
    for message in ("This model's maximum context length is 8192 tokens",
                    "the request exceeds the available context size",
                    "prompt is too long: 210000 tokens > 200000 maximum",
                    "Input validation error: too many tokens"):
        assert compaction.too_long(message), message
    for message in ("rate limit reached", "model not found", ""):
        assert not compaction.too_long(message), message


def test_dashboard_reads_only_the_connected_key(ui, monkeypatch):
    """/ui/usage ne compte que la clé connectée, quoi que demande la
    page ; l'Usage API, elle, voit tout et filtre sur demande."""
    seen = []

    async def read(fn, **kw):
        seen.append(kw["keys"])
        return {}

    monkeypatch.setattr(usage_api, "run_in_threadpool", read)
    login(ui)
    ui.client.get("/ui/usage?start_time=0&api_key_ids=autre")
    ui.client.get("/v1/organization/usage/completions?start_time=0",
                  headers={"Authorization": f"Bearer {KEY}"})
    ui.client.get("/v1/organization/usage/completions?start_time=0"
                  "&api_key_ids=a,b", headers={"Authorization": f"Bearer {KEY}"})
    assert seen == [[identity.owner(KEY)], None, ["a", "b"]]


def test_cookie_is_secure_behind_a_tls_reverse_proxy(ui):
    """NPM termine le TLS et le dit par X-Forwarded-Proto : le cookie est
    `Secure`. En HTTP direct, non — sinon il ne servirait plus."""
    r = ui.client.post("/ui/login", json={"key": KEY},
                       headers={"x-forwarded-proto": "https"})
    assert "secure" in r.headers["set-cookie"].lower()
    r = ui.client.post("/ui/login", json={"key": KEY})
    assert "secure" not in r.headers["set-cookie"].lower()


def test_incognito_chat_leaves_nothing_behind(ui, monkeypatch, caplog):
    """`X-Incognito: 1` : l'échange d'outils n'est pas rangé dans la
    mémoire du chat (une requête ordinaire, si), ses arguments ne vont pas
    dans les logs ; la requête suivante, elle, n'est pas incognito."""
    import logging
    from llm_proxy.core.settings import log as proxy_log
    monkeypatch.setattr(proxy_log, "propagate", True)
    caplog.set_level(logging.INFO)
    login(ui)
    body = {"model": "essai/qwen", "stream": True,
            "messages": [{"role": "user", "content": "Dernière version ?"}],
            "tools": [{"type": "web_search"}]}
    ui.replies = search_then_answer()
    r = ui.client.post("/ui/chat/completions", json=body,
                       headers={"x-incognito": "1"})
    assert r.status_code == 200 and ui.hosted.runs
    assert len(C.MEMORY) == 0
    ran = [m for m in caplog.messages if m.startswith("outil hébergé")]
    assert ran and all("(incognito)" in m for m in ran)
    caplog.clear()
    ui.replies = search_then_answer()
    assert ui.client.post("/ui/chat/completions", json=body).status_code == 200
    assert len(C.MEMORY) == 1
    ran = [m for m in caplog.messages if m.startswith("outil hébergé")]
    assert ran and not any("(incognito)" in m for m in ran)


def test_incognito_chat_never_declares_memory(ui, monkeypatch):
    """L'outil `memory` (persistant) est retiré d'une requête incognito,
    même déclaré ; une requête ordinaire le garde."""
    login(ui)
    everywhere(monkeypatch, C, "ENABLED", False)    # relais brut : `tools` tel quel
    for headers, kept in (({"x-incognito": "1"}, []),
                          ({}, [{"type": "memory"}])):
        ui.replies = [FakeUpstream(stream(*ANSWER_TURN))]
        chat_body = {"model": "essai/qwen", "stream": True,
                     "messages": [{"role": "user", "content": "Bonjour"}],
                     "tools": [{"type": "memory"}]}
        assert ui.client.post("/ui/chat/completions", json=chat_body,
                              headers=headers).status_code == 200
        assert ui.sent[-1]["tools"] == kept


def test_incognito_keeps_no_web_cache_and_short_lived_files():
    """Sous settings.INCOGNITO : le cache web ne range rien, et un fichier
    rendu n'est gardé que files.INCOGNITO_TTL."""
    from llm_proxy.storage import files
    from llm_proxy.core.settings import INCOGNITO
    from llm_proxy.tools import webcache
    cache = webcache.Cache(60, 8, 1000)
    store = files.Store(4 * 3600, 10_000, 10_000)
    token = INCOGNITO.set(True)
    try:
        cache.put("k", "v", 1)
        short = store.put("a.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    finally:
        INCOGNITO.reset(token)
    long = store.put("b.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    assert len(cache) == 0
    assert short.expires - long.expires < -3600


def test_chat_edits_an_attached_image(ui, monkeypatch):
    """/ui/images/edits : un corps JSON (image en data URL) devient le
    formulaire de /v1/images/edits — préfixe retiré, image lue dans ses
    octets ; refusé sans image lisible."""
    import base64
    from llm_proxy.core import multipart
    seen = []

    async def send_upstream(call, request, path, body):
        seen.append((path, request.headers["content-type"], body))
        return FakeUpstream(json.dumps({"data": [{"b64_json": "eA=="}]}).encode())

    monkeypatch.setattr(relaying, "send_upstream", send_upstream)
    login(ui)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 30
    body = {"model": "essai/flux", "prompt": "plus sombre", "size": "512x512",
            "image": "data:image/png;base64," + base64.b64encode(png).decode()}
    r = ui.client.post("/ui/images/edits", json=body)
    assert r.status_code == 200 and r.json()["data"][0]["b64_json"] == "eA=="
    path, ctype, raw = seen[-1]
    assert path == "v1/images/edits" and ctype.startswith("multipart/form-data")
    assert multipart.model_field(raw, ctype) == "flux"
    assert b"plus sombre" in raw and png in raw and b"image/png" in raw
    assert b'name="steps"' not in raw
    r = ui.client.post("/ui/images/edits", json={**body, "steps": 20})
    assert r.status_code == 200
    assert b'name="steps"\r\n\r\n20\r\n' in seen[-1][2]
    assert b'name="loras"' not in seen[-1][2]
    assert b'name="strength"' not in seen[-1][2]
    r = ui.client.post("/ui/images/edits", json={**body, "strength": 0.5})
    assert r.status_code == 200
    assert b'name="strength"\r\n\r\n0.5\r\n' in seen[-1][2]
    # Sous 1, l'image part deux fois : départ, puis référence.
    assert seen[-1][2].count(b'name="image[]"') == 2
    assert seen[-1][2].count(png) == 2
    r = ui.client.post("/ui/images/edits", json={
        **body, "loras": [{"name": "omni", "scale": 1}]})
    assert r.status_code == 200
    assert (b'name="loras"\r\n\r\n[{"name": "omni", "scale": 1}]\r\n'
            in seen[-1][2])
    assert ui.client.post("/ui/images/edits", json={
        **body, "image": "data:image/png;base64,AAAA"}).status_code == 400


def test_chat_transcribes_an_audio(ui, monkeypatch):
    """/ui/audio/transcriptions : un corps JSON (audio en data URL) devient
    le formulaire de /v1/audio/transcriptions — préfixe retiré, langue
    passée ; refusé sans audio reconnu, et chat fermé."""
    import base64
    from llm_proxy.core import multipart
    seen = []

    async def send_upstream(call, request, path, body):
        seen.append((path, request.headers["content-type"], body))
        return FakeUpstream(json.dumps({"text": "Bonjour."}).encode())

    monkeypatch.setattr(relaying, "send_upstream", send_upstream)
    wav = b"RIFF\x00\x00\x00\x00WAVEfmt " + b"0" * 30
    body = {"model": "essai/asr", "language": "French",
            "file": "data:audio/wav;base64," + base64.b64encode(wav).decode()}
    assert ui.client.post("/ui/audio/transcriptions", json=body).status_code == 401
    login(ui)
    r = ui.client.post("/ui/audio/transcriptions", json=body)
    assert r.status_code == 200 and r.json() == {"text": "Bonjour."}
    path, ctype, raw = seen[-1]
    assert path == "v1/audio/transcriptions" and ctype.startswith("multipart/form-data")
    assert multipart.model_field(raw, ctype) == "asr"
    assert wav in raw and b"audio/wav" in raw and b"French" in raw
    webm = "data:audio/webm;codecs=opus;base64," + base64.b64encode(b"\x1aE\xdf\xa3" + b"0" * 20).decode()
    assert ui.client.post("/ui/audio/transcriptions", json={**body, "file": webm}).status_code == 200
    assert ui.client.post("/ui/audio/transcriptions", json={
        **body, "file": "data:audio/wav;base64,AAAA"}).status_code == 400
    assert ui.client.post("/ui/audio/transcriptions", content="{}").status_code == 415
    everywhere(monkeypatch, dashboard, "UI_CHAT", False)
    assert ui.client.post("/ui/audio/transcriptions", json=body).status_code == 404


def test_healthz_says_only_ok_without_a_key(ui):
    """Auth active : sans clé, /healthz ne dit que « ok » — ni backends,
    ni outils (c'est ce que lit le HEALTHCHECK du conteneur)."""
    assert ui.client.get("/healthz").json() == {"status": "ok"}
    assert ui.client.get("/healthz", headers={
        "authorization": "Bearer faux"}).json() == {"status": "ok"}
    full = ui.client.get("/healthz", headers={
        "authorization": f"Bearer {KEY}"}).json()
    assert full["status"] == "ok" and "backends" in full
    # Avec la clé : le partage équitable de chaque backend, les chemins exemptés.
    assert all(isinstance(b["fair_share"], bool) for b in full["backends"].values())
    assert isinstance(full["exempt_paths"], list)


def test_the_page_reads_the_detail_under_its_session(ui):
    assert ui.client.get("/ui/health").status_code == 401
    login(ui)
    assert "backends" in ui.client.get("/ui/health").json()


def test_an_open_proxy_shows_its_health(proxy):
    assert "backends" in proxy.client.get("/healthz").json()


def test_premier_demarrage_sans_configuration(tmp_path, monkeypatch):
    """Sans data/config.toml : rien n'est créé, config.SETUP, la page le
    sait (/ui/session) et l'API répond 503 setup_required."""
    from llm_proxy import app as app_module
    from llm_proxy.core import config
    path = tmp_path / "config.toml"
    monkeypatch.setattr(config, "SETUP", False)
    assert config.load(str(path)) == {} and config.SETUP is True
    assert not path.exists()
    client = TestClient(app_module.app)
    assert client.get("/ui/session").json()["setup"] is True
    r = client.get("/v1/models")
    assert r.status_code == 503 and r.json()["error"]["type"] == "setup_required"
    assert client.get("/healthz").status_code == 200
    monkeypatch.setattr(config, "SETUP", False)
    assert client.get("/ui/session").json()["setup"] is False


def test_session_donne_la_version_de_l_image(ui, monkeypatch):
    """La version de l'image (LLM_PROXY_VERSION, posée par le Dockerfile)
    et son dépôt (LLM_PROXY_SOURCE) pour le bas du menu ; hors image,
    « dev » et aucun dépôt."""
    assert login(ui).status_code == 200
    monkeypatch.delenv("LLM_PROXY_VERSION", raising=False)
    monkeypatch.delenv("LLM_PROXY_SOURCE", raising=False)
    got = ui.client.get("/ui/session").json()
    assert (got["version"], got["source"]) == ("dev", "")
    monkeypatch.setenv("LLM_PROXY_VERSION", "v2026.11.15.3")
    monkeypatch.setenv("LLM_PROXY_SOURCE", "https://github.com/exemple/llm-proxy/")
    got = ui.client.get("/ui/session").json()
    assert (got["version"], got["source"]) == ("v2026.11.15.3", "https://github.com/exemple/llm-proxy")
    # La page en fait un lien : http(s) seulement.
    monkeypatch.setenv("LLM_PROXY_SOURCE", "javascript:alert(1)")
    assert ui.client.get("/ui/session").json()["source"] == ""
