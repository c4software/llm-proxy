"""L'historique du chat de la page : le magasin (conversations.py) et ses
routes sous /ui, cloisonnées par compte. Sur une base temporaire."""

import base64
import json

import pytest

from fakes import everywhere

from llm_proxy.access import auth
from llm_proxy.storage import conversations
from llm_proxy.ui import dashboard

JSON = {"content-type": "application/json"}
PNG = (b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


@pytest.fixture(autouse=True)
def base(monkeypatch, tmp_path):
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    monkeypatch.setattr(conversations, "MAX_TOTAL_BYTES", 2_000_000_000)
    everywhere(monkeypatch, dashboard, "UI_CHAT", True)


@pytest.fixture
def proxy(monkeypatch):
    from fastapi.testclient import TestClient
    from llm_proxy import app as A

    monkeypatch.setattr(auth, "PROXY_API_KEYS", frozenset({"sk-a", "sk-b"}))
    return TestClient(A.app)


def conv(cid="c1", **extra):
    return {"id": cid, "title": "Essai", "created": 1_700_000_000_000,
            "updated": 1_700_000_000_000, "messages": [], **extra}


def test_magasin_bornes_et_incognito(monkeypatch):
    conversations.save("a", "c1", conv())
    assert [c["id"] for c in conversations.list_all("a")] == ["c1"]
    assert conversations.list_all("b") == []
    with pytest.raises(conversations.HistoryError, match="incognito"):
        conversations.save("a", "c2", conv("c2", incognito=True))
    with pytest.raises(conversations.HistoryError):
        conversations.save("a", "c2", conv("autre"))          # id ≠ adresse
    with pytest.raises(conversations.HistoryError):
        conversations.save("a", "../x", conv("../x"))
    monkeypatch.setattr(conversations, "MAX_TOTAL_BYTES", 200)
    with pytest.raises(conversations.HistoryError, match="plein") as exc:
        conversations.save("a", "c3", conv("c3", system="x" * 300))
    assert exc.value.status == 413
    # Seules les images matricielles, et l'audio (une réponse lue à voix
    # haute, un audio à transcrire), sont gardés.
    with pytest.raises(conversations.HistoryError, match="images"):
        conversations.add_asset("a", "c1", "x.svg", b"<svg onload=alert(1)>")
    wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 28
    got = conversations.add_asset("a", "c1", "voix.wav", wav)
    assert got["type"] == "audio/wav"
    assert conversations.asset("a", got["id"])[:2] == ("audio/wav", "voix.wav")
    # Le micro : WebM (Chrome), MP4 (Safari).
    assert conversations.add_asset("a", "c1", "m.webm", b"\x1aE\xdf\xa3" + b"\0" * 20)["type"] == "audio/webm"
    assert conversations.add_asset("a", "c1", "m.m4a", b"\0\0\0\x20ftypM4A " + b"\0" * 20)["type"] == "audio/mp4"


def test_un_texte_coupe_au_milieu_d_un_emoji_s_enregistre(proxy):
    """La page coupe un titre ou l'aperçu d'un résultat à un nombre de
    caractères : une moitié d'emoji n'empêche pas l'enregistrement."""
    proxy.post("/ui/login", json={"key": "sk-a"})
    half = "\ud83d"
    doc = conv(title="Titre " + half, messages=[{"role": "assistant", "content": "Entier 😀",
                                                "tools": [{"preview": "coupé " + half}]}])
    assert proxy.put("/ui/conversations/c1", content=json.dumps(doc), headers=JSON).status_code == 200
    got = proxy.get("/ui/conversations/c1").json()
    assert got["title"].startswith("Titre ") and got["messages"][0]["content"] == "Entier 😀"
    assert proxy.patch("/ui/conversations/c1", content=json.dumps({"title": "Autre " + half}),
                       headers=JSON).status_code == 200


def test_images_orphelines_effacees(monkeypatch):
    kept = conversations.add_asset("a", "c1", "garde.png", PNG)
    gone = conversations.add_asset("a", "c1", "perdue.png", PNG)
    doc = conv(messages=[{"role": "user", "attachments": [{"data": kept["url"]}]}])
    # Pas encore citée, mais récente : gardée.
    conversations.save("a", "c1", doc)
    assert conversations.asset("a", gone["id"]) is not None
    monkeypatch.setattr(conversations, "ORPHAN_GRACE", -1)
    conversations.save("a", "c1", doc)
    assert conversations.asset("a", gone["id"]) is None
    assert conversations.asset("a", kept["id"])[2] == PNG
    assert conversations.delete("a", "c1") == 1
    assert conversations.asset("a", kept["id"]) is None
    # Une image d'une conversation jamais enregistrée : à la lecture.
    lost = conversations.add_asset("a", "jamais", "x.png", PNG)
    conversations.list_all("a")
    assert conversations.asset("a", lost["id"]) is None


def test_suppression_rend_la_place():
    conversations.save("a", "c1", conv())
    for i in range(20):
        conversations.add_asset("a", "c1", f"{i}.png", PNG + b"\0" * 100_000)
    conversations.delete("a", "c1")
    vacuum, free = conversations._run(lambda conn: (
        conn.execute("PRAGMA auto_vacuum").fetchone(),
        conn.execute("PRAGMA freelist_count").fetchone()))
    assert vacuum == (2,)                                           # INCREMENTAL
    assert free == (0,)


def test_routes_du_compte_connecte(proxy, monkeypatch):
    proxy.post("/ui/login", json={"key": "sk-a"})
    r = proxy.post("/ui/assets", json={"conversation": "c1", "name": "i.png", "data": PNG_URL})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("/ui/assets/") and r.json()["type"] == "image/png"
    doc = conv(messages=[{"role": "assistant", "attachments": [{"kind": "image", "data": url}]}])
    assert proxy.put("/ui/conversations/c1", json=doc).json() == {"id": "c1", "saved": True, "rev": 1}
    j = proxy.get("/ui/conversations").json()
    assert j["data"] == [doc] and j["usage"]["conversations"] == 1
    got = proxy.get(url)
    assert got.content == PNG and got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    # Les écritures exigent du JSON ; une image doit en être une.
    assert proxy.put("/ui/conversations/c1", content=b"{}",
                     headers={"content-type": "text/plain"}).status_code in (400, 415)
    bad = "data:text/html;base64," + base64.b64encode(b"<script>").decode()
    assert proxy.post("/ui/assets", json={"conversation": "c1", "data": bad}).status_code == 400
    # Un autre compte ne voit ni la conversation ni l'image.
    proxy.cookies.clear()
    proxy.post("/ui/login", json={"key": "sk-b"})
    assert proxy.get("/ui/conversations").json()["data"] == []
    assert proxy.get(url).status_code == 404
    assert proxy.delete("/ui/conversations/c1").json()["deleted"] is False
    proxy.cookies.clear()
    proxy.post("/ui/login", json={"key": "sk-a"})
    assert proxy.delete("/ui/conversations/c1").json()["deleted"] is True
    assert proxy.get(url).status_code == 404
    # Le chat de la page fermé ([ui].chat) : ces routes n'existent pas.
    everywhere(monkeypatch, dashboard, "UI_CHAT", False)
    assert proxy.get("/ui/conversations").status_code == 404


def test_un_fichier_produit_est_garde_et_servi_en_telechargement(proxy):
    """Un fichier produit par un outil de la page (une archive, du HTML
    écrit par le modèle) est gardé quel que soit son type, et servi en
    téléchargement sans rien exécuter ; sans `produced`, refusé comme
    avant. Un autre compte ne le lit pas."""
    proxy.post("/ui/login", json={"key": "sk-a"})
    zipped = b"PK\x03\x04" + b"\0" * 40
    for name, data in (("projet.zip", zipped), ("page.html", b"<script>alert(1)</script>")):
        url = "data:application/octet-stream;base64," + base64.b64encode(data).decode()
        body = {"conversation": "c1", "name": name, "data": url}
        assert proxy.post("/ui/assets", json=body).status_code == 400, name
        r = proxy.post("/ui/assets", json={**body, "produced": True})
        assert r.status_code == 200, (name, r.text)
        assert r.json()["type"] == "application/octet-stream" and r.json()["size"] == len(data), name
        got = proxy.get(r.json()["url"])
        assert got.content == data, name
        assert got.headers["content-type"] == "application/octet-stream", name
        assert got.headers["content-disposition"].startswith("attachment;"), name
        assert name in got.headers["content-disposition"], name
        assert got.headers["x-content-type-options"] == "nosniff", name
        assert "sandbox" in got.headers["content-security-policy"], name
    # Une image produite reste une image, montrée en ligne.
    png = proxy.post("/ui/assets", json={"conversation": "c1", "name": "g.png",
                                         "data": PNG_URL, "produced": True}).json()
    assert png["type"] == "image/png"
    assert proxy.get(png["url"]).headers["content-disposition"].startswith("inline;")
    proxy.cookies.clear()
    proxy.post("/ui/login", json={"key": "sk-b"})
    assert proxy.get(r.json()["url"]).status_code == 404


def test_revision_refuse_un_ecrit_perime(proxy):
    """Deux onglets sur la même conversation : celui qui écrit sur une
    révision dépassée reçoit 409 (et la révision courante) au lieu
    d'écraser l'autre ; sans If-Match (une page d'avant), pas de contrôle."""
    proxy.post("/ui/login", json={"key": "sk-a"})
    assert proxy.put("/ui/conversations/c1", json=conv()).json()["rev"] == 1
    got = proxy.get("/ui/conversations/c1").json()
    assert got["rev"] == 1
    a = proxy.put("/ui/conversations/c1", json=conv(title="A"), headers={"if-match": "1"})
    assert a.json()["rev"] == 2
    b = proxy.put("/ui/conversations/c1", json=conv(title="B"), headers={"if-match": "1"})
    assert b.status_code == 409 and b.headers["etag"] == '"2"'
    assert proxy.get("/ui/conversations/c1").json()["title"] == "A"
    assert proxy.put("/ui/conversations/c1", json=conv(title="B")).json()["rev"] == 3
    # La révision envoyée dans le document n'y est pas gardée.
    proxy.put("/ui/conversations/c1", json=conv(rev=99), headers={"if-match": "3"})
    assert conversations.get("a", "c1") is None            # cloisonné par compte
    assert proxy.get("/ui/conversations?summary=1").json()["data"][0]["rev"] == 4
    assert proxy.put("/ui/conversations/c1", json=conv(), headers={"if-match": "x"}).status_code == 400


def test_base_d_avant_recoit_la_revision(monkeypatch, tmp_path):
    import sqlite3
    path = str(tmp_path / "ancienne.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE conversations (
        owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
        created REAL NOT NULL, updated REAL NOT NULL, doc TEXT NOT NULL,
        PRIMARY KEY (owner, id))""")
    conn.execute("INSERT INTO conversations VALUES ('a', 'c1', 't', 1, 1, '{\"id\": \"c1\"}')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(conversations, "DB_PATH", path)
    assert conversations.get("a", "c1") == {"id": "c1", "rev": 0}
    assert conversations.save("a", "c1", conv(), base=0) == 1
    assert conversations.summaries("a", 10)[0]["pinned"] is False


def test_une_conversation_epinglee_ouvre_la_liste(proxy):
    proxy.post("/ui/login", json={"key": "sk-a"})
    for i in range(4):
        proxy.put(f"/ui/conversations/c{i}", json=conv(f"c{i}", updated=1_700_000_000_000 + i))
    menu = lambda **q: [(c["id"], c["pinned"]) for c in proxy.get(  # noqa: E731
        "/ui/conversations", params={"summary": 1, **q}).json()["data"]]
    # Épingler ne compte pas une révision : un autre onglet peut enregistrer.
    assert proxy.patch("/ui/conversations/c0", json={"pinned": True}).json() == {"id": "c0", "rev": 1}
    assert menu(limit=2) == [("c0", True), ("c3", False)]
    assert menu(limit=2, offset=2) == [("c2", False), ("c1", False)]
    assert proxy.get("/ui/conversations", params={"q": "essai"}).json()["data"][-1]["pinned"] is True
    # Un enregistrement la laisse épinglée, et rien n'entre dans le document.
    assert proxy.put("/ui/conversations/c0", json=conv("c0"), headers={"if-match": "1"}).status_code == 200
    assert menu(limit=1) == [("c0", True)] and "pinned" not in proxy.get("/ui/conversations/c0").json()
    for bad in ({"pinned": 1}, {"pinned": "oui"}, {}, {"pinned": False, "title": "Les deux"}):
        assert proxy.patch("/ui/conversations/c0", json=bad).status_code == 400, bad
    # Un autre compte ne la touche pas.
    proxy.cookies.clear()
    proxy.post("/ui/login", json={"key": "sk-b"})
    assert proxy.patch("/ui/conversations/c0", json={"pinned": False}).status_code == 404
    proxy.cookies.clear()
    proxy.post("/ui/login", json={"key": "sk-a"})
    assert menu(limit=1) == [("c0", True)]
    proxy.patch("/ui/conversations/c0", json={"pinned": False})
    assert menu(limit=1) == [("c3", False)]


def test_copier_une_conversation_jusqu_a_un_message(proxy, monkeypatch):
    proxy.post("/ui/login", json={"key": "sk-a"})
    image = lambda cid="c1": proxy.post("/ui/assets", json={  # noqa: E731
        "conversation": cid, "name": "i.png", "data": PNG_URL}).json()["url"]
    first, later, other = image(), image(), image("c0")
    cites = f" {other} /ui/assets/exemple"             # d'une autre conversation, ou de personne
    versions = lambda *ats: [{"type": "html", "content": str(at), "at": at} for at in ats]  # noqa: E731
    doc = conv(model="m", tools=["run_js"], linuxNetwork=True, folder={"name": "d"}, webhook="w", reminder="r",
               queue=[{"id": "q", "content": "après"}], messages=[
        {"id": "u1", "role": "user", "content": "un", "attachments": [{"kind": "image", "data": first}]},
        {"id": "r1", "role": "assistant", "content": "voir " + first + cites, "started": 1000, "run": "x"},
        {"id": "u2", "role": "user", "content": "deux", "attachments": [{"kind": "image", "data": later}]},
        {"id": "r2", "role": "assistant", "content": "", "started": 3000, "serverTurn": True}],
        artifacts=[{"id": "a", "title": "A", "network": True, "versions": versions(2500, 9000)},
                   {"id": "b", "title": "B", "versions": versions(9000)}])
    proxy.put("/ui/conversations/c1", json=doc)
    made = proxy.post("/ui/conversations/c1/copy", json={"until": "r1"}).json()
    assert (made["title"], made["count"], made["rev"]) == ("Essai (copie)", 2, 1)
    got = proxy.get("/ui/conversations/" + made["id"]).json()
    assert [m["id"] for m in got["messages"]] == ["u1", "r1"]
    assert (got["model"], got["tools"]) == ("m", ["run_js"])
    # Ni la file, ni ce qui valait pour l'autre seulement (dont l'accès au
    # réseau d'un artifact) ; les artifacts d'alors.
    assert not {"queue", "linuxNetwork", "folder", "webhook", "reminder"} & set(got)
    assert "run" not in got["messages"][1], "la course reste à l'original"
    assert got["artifacts"] == [{"id": "a", "title": "A", "versions": versions(2500)}]
    # L'image est la sienne : supprimer l'original ne la retire pas.
    url = got["messages"][0]["attachments"][0]["data"]
    assert url != first and got["messages"][1]["content"] == "voir " + url + cites
    proxy.delete("/ui/conversations/c1")
    assert proxy.get(first).status_code == 404
    assert proxy.get(url).content == PNG

    cid = made["id"]
    copy = lambda cid, until: proxy.post(f"/ui/conversations/{cid}/copy", json={"until": until}).status_code  # noqa: E731
    assert proxy.post(f"/ui/conversations/{cid}/copy", json={"until": "r1"}).json()["title"] == "Essai (copie)"
    assert (copy(cid, "zz"), copy("zz", "r1"), copy(cid, None)) == (404, 404, 400)
    doc["id"] = "c2"
    proxy.put("/ui/conversations/c2", json=doc)
    assert copy("c2", "r2") == 409                      # une réponse du proxy en cours
    # Des champs d'une forme inattendue n'empêchent pas de copier le reste.
    odd = conv("c3", messages=["?", {"id": "r1", "role": "assistant", "started": "hier"},
                               {"id": "u2", "started": False}, {"id": "r2", "started": 5}],
               artifacts=["?", {"id": "a"}, {"id": "b", "versions": ["?", {"at": "x"}, {"at": 9}, {"at": 1}]}])
    proxy.put("/ui/conversations/c3", json=odd)
    made = proxy.post("/ui/conversations/c3/copy", json={"until": "r1"}).json()
    assert proxy.get("/ui/conversations/" + made["id"]).json()["artifacts"] == [{"id": "b", "versions": [{"at": 1}]}]
    # Refusée, elle ne laisse rien : ni conversation, ni images.
    usage = lambda: proxy.get("/ui/conversations").json()["usage"]["bytes"]  # noqa: E731
    before = usage()
    with monkeypatch.context() as m:
        m.setattr(conversations, "MAX_DOC_BYTES", 10)
        assert copy(cid, "r1") == 413
    assert usage() == before
    monkeypatch.setattr(conversations, "MAX_TOTAL_BYTES", before + 100)
    assert copy(cid, "r1") == 413 and usage() == before
    proxy.cookies.clear()
    proxy.post("/ui/login", json={"key": "sk-b"})
    assert copy(cid, "r1") == 404


def test_resumes_par_pages_une_seule_et_recherche(proxy):
    proxy.post("/ui/login", json={"key": "sk-a"})
    for i in range(5):
        doc = conv(f"c{i}", title=f"Conv {i}", updated=1_700_000_000_000 + i * 1000,
                   messages=[{"role": "user", "content": f"Réponse numéro {i}"}] * (i + 1))
        proxy.put(f"/ui/conversations/c{i}", json=doc)
    # Le menu : des résumés, sans les messages, la plus récente d'abord.
    j = proxy.get("/ui/conversations?summary=1&limit=2").json()
    assert j["data"] == [
        {"id": "c4", "title": "Conv 4", "created": 1_700_000_000_000,
         "updated": 1_700_000_004_000, "count": 5, "rev": 1, "pinned": False},
        {"id": "c3", "title": "Conv 3", "created": 1_700_000_000_000,
         "updated": 1_700_000_003_000, "count": 4, "rev": 1, "pinned": False}]
    assert j["next"] == 2 and j["usage"]["conversations"] == 5
    j = proxy.get("/ui/conversations?summary=1&limit=2&offset=4").json()
    assert [c["id"] for c in j["data"]] == ["c0"] and j["next"] is None
    # Une conversation, entière ; d'un autre compte : inconnue.
    assert len(proxy.get("/ui/conversations/c2").json()["messages"]) == 3
    assert proxy.get("/ui/conversations/zz").status_code == 404
    assert proxy.get("/ui/conversations/..%2Fx").status_code in (400, 404)
    # La recherche : chaque mot, sans casse ni accents, titre ou messages.
    found = proxy.get("/ui/conversations", params={"q": "REPONSE 3"}).json()["data"]
    assert [c["id"] for c in found] == ["c3"]
    found = proxy.get("/ui/conversations", params={"q": "conv"}).json()["data"]
    assert [c["id"] for c in found] == ["c4", "c3", "c2", "c1", "c0"]
    assert proxy.get("/ui/conversations", params={"q": "role"}).json()["data"] == []
    proxy.cookies.clear()
    proxy.post("/ui/login", json={"key": "sk-b"})
    assert proxy.get("/ui/conversations/c2").status_code == 404
    assert proxy.get("/ui/conversations", params={"q": "conv"}).json()["data"] == []
