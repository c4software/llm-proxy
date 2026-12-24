"""Le partage d'une conversation par un lien (storage/shares.py,
ui/share_routes.py) : ce que la copie montre, à qui, et jusqu'à quand."""

import base64
import json
import re
import sqlite3
import time
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from fakes import admin_and_user, bearer, everywhere

from llm_proxy.access import auth
from llm_proxy.storage import conversations, files, shares, tasks
from llm_proxy.ui import dashboard

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


@pytest.fixture
def pages(proxy, monkeypatch):
    """Le partage ouvert ; `pages()` : le navigateur d'un compte (une clé),
    `pages(None)` : celui d'un inconnu, sans clé ni session."""
    monkeypatch.setattr(auth, "PROXY_API_KEYS", frozenset({"sk-a", "sk-b"}))
    everywhere(monkeypatch, dashboard, "UI_CHAT", True)
    monkeypatch.setattr(shares, "ENABLED", True)

    def browser(key="sk-a"):
        client = TestClient(proxy.client.app)
        if key:
            assert client.post("/ui/login", json={"key": key}).status_code == 200
        return client
    return browser


def conv(cid="c1", **extra):
    return {"id": cid, "title": "Essai", "created": 1_700_000_000_000, "updated": 1_700_000_000_000,
            "messages": [{"id": "m1", "role": "user", "content": "Bonjour"},
                         {"id": "m2", "role": "assistant", "content": "Salut", "model": "essai/m"}], **extra}


def listed(client, cid="c1"):
    """Le partage de la conversation, tel que la page le lit ; None sans."""
    return next((s for s in client.get("/ui/shares").json()["shares"] if s["conversation"] == cid), None)


def share(client, cid="c1", **body):
    r = client.post(f"/ui/conversations/{cid}/share", json={"days": 7, **body})
    assert r.status_code == 200, r.text
    return r.json()["share"]


# ── ce que montre le lien ───────────────────────────────────────────────

def test_le_lien_montre_les_echanges_a_un_inconnu_et_rien_de_prive(pages):
    """Sans compte : les messages, leurs images et leurs sources. Jamais le
    prompt système, le contenu d'un fichier, un artifact ou un résumé ; le
    raisonnement et les outils, seulement s'ils ont été demandés."""
    a, visitor = pages(), pages(None)
    image = a.post("/ui/assets", json={"conversation": "c1", "name": "i.png", "data": PNG_URL}).json()["url"]
    secret = a.post("/ui/assets", json={"conversation": "c1", "name": "autre.png", "data": PNG_URL}).json()["url"]
    elsewhere = a.post("/ui/assets", json={"conversation": "c2", "name": "c2.png", "data": PNG_URL}).json()["url"]
    a.put("/ui/conversations/c1", json=conv(
        system="SECRET-systeme", artifacts=[{"content": "SECRET-artifact"}],
        messages=[
            {"id": "m0", "role": "summary", "content": "SECRET-resume"},
            {"id": "m1", "role": "user", "content": "Bonjour", "attachments": [
                {"kind": "image", "name": "i.png", "data": image},
                {"kind": "image", "name": "c2.png", "data": elsewhere},
                {"kind": "text", "name": "notes.txt", "data": "SECRET-texte"},
                {"kind": "file", "name": "budget.xlsx", "size": 12, "data": secret}]},
            {"id": "m2", "role": "assistant", "content": "Salut", "model": "essai/m",
             "reasoning": "DETAIL-reflexion", "files": [{"name": "r.csv", "content": "SECRET-csv"}],
             "sources": [{"url": "https://exemple.fr/", "title": "Exemple", "text": "SECRET-source"},
                         {"url": "javascript:alert(1)", "title": "piège"}],
             "tools": [{"id": "t", "name": "sql", "arguments": "{\"q\":\"DETAIL-arguments\"}", "status": "done",
                        "chars": 9, "preview": "DETAIL-resultat", "result": "SECRET-resultat"}],
             "steps": [{"content": "", "reasoningEnd": 16, "contentEnd": 0, "toolsEnd": 1,
                        "calls": [{"result": "SECRET-appel"}]}]}]))

    url = share(a)["url"]
    page = visitor.get(url)
    assert page.status_code == 200 and "Conversation partagée" in page.text
    # Un reverse proxy peut n'ouvrir que /share/ : la page ne demande rien ailleurs.
    script = re.search(r'src="([^"]+)"', page.text)[1]
    assert script.startswith("/share/") and visitor.get(script).status_code == 200
    got = visitor.get(url + "/data")
    assert "SECRET" not in got.text and "DETAIL" not in got.text
    question, answer = got.json()["messages"]
    assert (question["content"], answer["content"], answer["model"]) == ("Bonjour", "Salut", "essai/m")
    assert [x["name"] for x in question["attachments"]] == ["i.png", "c2.png", "notes.txt", "budget.xlsx"]
    assert [s["url"] for s in answer["sources"]] == ["https://exemple.fr/"]
    # Ses images, et elles seules : ni un autre fichier de la conversation, ni
    # celle d'une autre conversation, ni la route du compte.
    aid = question["attachments"][0]["asset"]
    assert visitor.get(f"{url}/assets/{aid}").content == PNG
    for other in (secret, elsewhere):
        assert visitor.get(f"{url}/assets/{other.rsplit('/', 1)[1]}").status_code == 404
    assert visitor.get(image).status_code == 401

    # Les détails demandés : la réflexion, les arguments, le début du résultat.
    assert share(a, details=True)["url"] == url
    full = visitor.get(url + "/data").text
    assert "SECRET" not in full
    for part in ("DETAIL-reflexion", "DETAIL-arguments", "DETAIL-resultat"):
        assert part in full, part


def test_le_lien_d_un_fichier_rendu_par_un_outil_n_est_pas_dans_la_copie(pages, monkeypatch):
    """Ce lien s'ouvre sans clé : la copie n'en garde que le nom — et les
    positions des tours, comptées comme JavaScript, suivent le texte."""
    monkeypatch.setattr(files, "PUBLIC_URL", "https://proxy.exemple.fr")
    a, visitor = pages(), pages(None)
    image, table = (files.STORE.put(name, data) for name, data in (("fig.png", PNG), ("paié.csv", b"a,b")))
    first = f"😀 Voici {image.markdown} et {table.markdown}."
    second = f" Aussi {table.url}, puis la fin."
    units = len(first.encode("utf-16-le")) // 2
    quoted = quote(f"{table.url} et {image.url}", safe="")
    escaped = [quoted, quote(quoted), f"_{table.url.rsplit('/', 1)[0]}_", table.url.replace("/v1/", "//v1//"),
               *(table.url.replace("/", sep) for sep in ("\\/", "\\\\/", "\\u002f"))]
    a.put("/ui/conversations/c1", json=conv(title=f"Lis {table.url}", messages=[
        {"id": "m1", "role": "user", "content": " ".join(escaped)},
        {"id": "m2", "role": "assistant", "content": first + second, "reasoning": f"Je lis {table.url}",
         "sources": [{"url": table.url, "title": "fichier"}],
         "tools": [{"id": "t", "name": "code_execution", "status": "done", "arguments": json.dumps({"u": table.url}),
                    "preview": table.markdown}],
         "steps": [{"content": first, "contentEnd": units, "reasoningEnd": 0, "toolsEnd": 1,
                    "calls": [{"id": "t", "result": table.url}]}]}]))
    url = share(a, details=True)["url"]
    got = visitor.get(url + "/data")
    assert table.token not in got.text and image.token not in got.text
    answer = got.json()["messages"][1]
    mention = "*(fichier non partagé)*"
    head = f"😀 Voici `fig.png` {mention} et `paié.csv` {mention}."
    assert answer["content"] == head + " Aussi paié.csv, puis la fin."
    step = answer["steps"][0]
    assert step["content"] == head and step["contentEnd"] == len(head.encode("utf-16-le")) // 2


def test_un_message_n_est_change_que_la_ou_il_cite_un_fichier_du_proxy(pages):
    """L'adresse d'une autre API reste ; un texte conçu pour faire retourner
    en arrière la recherche des liens (il peut venir d'un webhook) se partage
    comme un autre — sans quoi ce test ne finirait pas."""
    a, visitor = pages(), pages(None)
    other = "curl https://api.exemple.fr/v1/files/file-abc123/content -H 'x' # [doc](https://exemple.fr/v1/files/{file_id})"
    trap = "[" * 500 + "](https://h/v1/files/" + "t" * 32 + "/" + "a" * 300_000
    a.put("/ui/conversations/c1", json=conv(messages=[
        {"id": "m1", "role": "user", "content": other}, {"id": "m2", "role": "user", "content": trap},
        {"id": "m3", "role": "user", "content": "[" * 300_000}, {"id": "m4", "role": "user", "content": "https:" * 50_000}]))
    got = visitor.get(share(a)["url"] + "/data").json()["messages"]
    assert got[0]["content"] == other
    assert "t" * 32 not in got[1]["content"]
    assert [len(m["content"]) for m in got[2:]] == [300_000, 300_000]


def test_la_copie_dit_ce_qui_manque_a_une_reponse_et_qui_a_ecrit_une_question(pages):
    """Une réponse coupée ou en erreur ne passe pas pour complète (l'erreur
    elle-même n'est pas montrée), un appel sans résultat ne « court » plus,
    une question d'un webhook ne passe pas pour écrite par l'auteur."""
    a, visitor = pages(), pages(None)
    a.put("/ui/conversations/c1", json=conv(messages=[
        {"id": "m1", "role": "user", "content": "Alerte", "webhook": {"name": "SECRET-nom", "at": 1}},
        {"id": "m2", "role": "assistant", "content": "", "error": "SECRET-erreur"},
        {"id": "m3", "role": "user", "content": "Encore"},
        {"id": "m4", "role": "assistant", "content": "Début", "cut": "length",
         "tools": [{"id": "t", "name": "sql", "status": "running", "arguments": "{}"}]},
        {"id": "m5", "role": "assistant", "content": "Quittée entre deux requêtes", "step": {"calls": []}},
        {"id": "m6", "role": "assistant", "content": "Quittée en chemin", "started": 1},
        {"id": "m7", "role": "assistant", "content": "Entière", "started": 1, "duration": 2}]))
    got = visitor.get(share(a, details=True)["url"] + "/data")
    assert "SECRET" not in got.text
    messages = got.json()["messages"]
    assert [m.get("origin") for m in messages if m["role"] == "user"] == ["webhook", None]
    assert [m["partial"] for m in messages if m["role"] == "assistant"] == [True, True, True, True, False]
    assert messages[3]["tools"][0]["status"] == "error"


def test_la_copie_est_figee_jusqu_a_ce_que_le_partage_soit_refait(pages, monkeypatch):
    a, visitor = pages(), pages(None)
    monkeypatch.setattr(conversations, "ORPHAN_GRACE", -1)
    image = a.post("/ui/assets", json={"conversation": "c1", "name": "i.png", "data": PNG_URL}).json()["url"]
    shown = {"id": "m1", "role": "user", "content": "Avant", "attachments": [
        {"kind": "image", "name": "i.png", "data": image}]}
    a.put("/ui/conversations/c1", json=conv(messages=[shown]))
    first = share(a, days=30)
    assert (first["days"], first["changed"]) == (30, False)
    # La question changée, son image retirée : la copie garde les deux.
    a.put("/ui/conversations/c1", json=conv(messages=[{"id": "m1", "role": "user", "content": "Après"}]))
    assert listed(a)["changed"] is True
    copy = visitor.get(first["url"] + "/data").json()["messages"][0]
    assert copy["content"] == "Avant"
    picture = f"{first['url']}/assets/{copy['attachments'][0]['asset']}"
    assert visitor.get(picture).content == PNG
    again = share(a)
    assert again["url"] == first["url"] and again["changed"] is False
    assert visitor.get(first["url"] + "/data").json()["messages"][0]["content"] == "Après"
    assert visitor.get(picture).status_code == 404


def test_la_page_publique_n_est_ni_indexee_ni_gardee_ni_encadree(pages):
    a, visitor = pages(), pages(None)
    a.put("/ui/conversations/c1", json=conv())
    url = share(a)["url"]
    for path in (url, url + "/data", "/share/inconnu"):
        headers = visitor.get(path).headers
        assert headers["cache-control"] == "no-store", path
        assert "noindex" in headers["x-robots-tag"], path
        assert headers["x-frame-options"] == "DENY", path


# ── jusqu'à quand ───────────────────────────────────────────────────────

def test_un_lien_ferme_ne_repond_plus(pages, monkeypatch):
    """Arrêté, échu, sa conversation supprimée, le partage désactivé ou son
    compte retiré : 404, page comprise."""
    a, visitor = pages(), pages(None)
    clock = time.time

    def closed(url, why):
        for path in (url, url + "/data"):
            assert visitor.get(path).status_code == 404, (why, path)

    def fresh(**body):
        a.put("/ui/conversations/c1", json=conv())
        url = share(a, **body)["url"]
        assert visitor.get(url + "/data").status_code == 200
        return url

    first = fresh()
    assert a.delete("/ui/conversations/c1/share").json()["deleted"] is True
    closed(first, "arrêté")
    url = fresh()
    assert url != first, "un lien arrêté ne revient pas"
    a.delete("/ui/conversations/c1")
    closed(url, "conversation supprimée")

    url = fresh(days=1)
    with monkeypatch.context() as m, sqlite3.connect(conversations.DB_PATH) as base:
        version = lambda: base.execute("PRAGMA data_version").fetchone()  # noqa: E731
        # Pour les partages seulement : la session du compte, elle, tient.
        m.setattr(shares, "time", SimpleNamespace(time=lambda: clock() + 86401))
        before = version()
        closed(url, "échu")
        assert version() == before, "un inconnu ne fait rien écrire dans la base"
        assert a.get("/ui/shares").json()["shares"] == []
    url = fresh(days=0)
    with monkeypatch.context() as m:
        m.setattr(shares.time, "time", lambda: clock() + 10 * 365 * 86400)
        assert visitor.get(url + "/data").status_code == 200, "sans limite"
    with monkeypatch.context() as m:
        m.setattr(shares, "ENABLED", False)
        closed(url, "désactivé")
        assert a.get("/ui/shares").status_code == 404
        assert a.get("/ui/session").json()["share"] is None
    with monkeypatch.context() as m:
        m.setattr(auth, "PROXY_API_KEYS", frozenset({"sk-b"}))
        closed(url, "clé retirée")


def test_le_lien_d_un_compte_bloque_ne_repond_plus(idp, monkeypatch):
    everywhere(monkeypatch, dashboard, "UI_CHAT", True)
    monkeypatch.setattr(shares, "ENABLED", True)
    alice, bob, bob_id = admin_and_user(idp)
    bob.put("/ui/conversations/c1", json=conv())
    url = share(bob)["url"]
    visitor = TestClient(idp.client.app)
    assert visitor.get(url + "/data").status_code == 200
    assert alice.patch(f"/ui/users/{bob_id}", json={"role": "pending"}).status_code == 200
    assert visitor.get(url + "/data").status_code == 404


# ── qui partage quoi ────────────────────────────────────────────────────

def test_un_compte_ne_partage_ni_n_arrete_la_conversation_d_un_autre(pages):
    a, b = pages(), pages("sk-b")
    a.put("/ui/conversations/c1", json=conv())
    url = share(a)["url"]
    assert b.post("/ui/conversations/c1/share", json={"days": 7}).status_code == 404
    assert b.get("/ui/shares").json()["shares"] == []
    assert b.delete("/ui/conversations/c1/share").json()["deleted"] is False
    assert pages(None).get(url + "/data").status_code == 200
    assert listed(a)["url"] == url


def test_ne_se_partage_que_la_version_que_voit_l_auteur_et_finie(pages, monkeypatch):
    """Un onglet en retard ne partage pas des messages qu'il n'affiche pas ;
    ni personne une réponse que le proxy écrit encore."""
    a = pages()
    rev = a.put("/ui/conversations/c1", json=conv()).json()["rev"]
    a.put("/ui/conversations/c1", json=conv(title="Suite, ailleurs"))
    ask = lambda **h: a.post("/ui/conversations/c1/share", json={"days": 7}, headers=h)  # noqa: E731
    late = ask(**{"if-match": str(rev)})
    assert late.status_code == 409 and late.json()["error"]["type"] == "conflict"
    assert ask(**{"if-match": "x"}).status_code == 400
    assert listed(a) is None
    assert ask(**{"if-match": str(rev + 1)}).status_code == 200
    a.delete("/ui/conversations/c1/share")
    with monkeypatch.context() as m:
        m.setattr(tasks, "ENABLED", True)
        m.setattr(tasks, "running_in", lambda owner, cid: {"id": "t"})
        assert ask().status_code == 409, "tâche longue"
    a.put("/ui/conversations/c1", json=conv(messages=[
        {"id": "m1", "role": "user", "content": "Alerte"},
        {"id": "m2", "role": "assistant", "content": "", "serverTurn": True, "started": round(time.time() * 1000)}]))
    assert ask().status_code == 409, "réponse d'un webhook"
    assert listed(a) is None
    # Restée ainsi après un redémarrage du proxy : elle ne finira plus.
    with monkeypatch.context() as m:
        now = time.time() + 3600
        m.setattr(shares.time, "time", lambda: now)
        assert ask().status_code == 200


def test_partages_refuses(pages):
    a = pages()
    a.put("/ui/conversations/c1", json=conv())
    a.put("/ui/conversations/vide", json=conv("vide", messages=[]))
    for cid, body, status in (("c1", {"days": 2}, 400), ("c1", {"days": True}, 400), ("c1", {}, 400),
                              ("c1", [], 400), ("inconnue", {"days": 7}, 404), ("vide", {"days": 7}, 400)):
        r = a.post(f"/ui/conversations/{cid}/share", json=body)
        assert r.status_code == status, (cid, body, r.text)
    form = a.post("/ui/conversations/c1/share", content=json.dumps({"days": 7}),
                  headers={"content-type": "text/plain"})
    assert form.status_code == 415


def test_sans_cle_seules_les_routes_du_lien_s_ouvrent(pages, proxy, caplog):
    """Un autre chemin ou une écriture sous /share/ exige une clé, comme
    ailleurs ; ni le refus ni le relais ne mettent le jeton au journal."""
    a, visitor = pages(), pages(None)
    a.put("/ui/conversations/c1", json=conv())
    url = share(a)["url"]
    caplog.clear()
    caplog.set_level("INFO", logger="albert-proxy")
    token = url.rsplit("/", 1)[1]
    for method, path in (("GET", url + "/v1/models"), ("HEAD", f"/SHARE/{token}"), ("GET", f"/share//{token}"),
                         ("GET", url + "/assets/a/b"), ("GET", "/share/"),
                         ("GET", url + "/data/"), ("POST", url), ("POST", url + "/data"), ("DELETE", url),
                         ("POST", "/share/static/assets/share-abc123.js")):
        r = visitor.request(method, path, follow_redirects=False)
        assert r.status_code == 401, (method, path, r.status_code)
    for path in (url, url + "/data"):
        assert visitor.head(path).status_code == 200, path
    visitor.get(url + "/ailleurs", headers=bearer("sk-a"))   # jusqu'au relais
    said = [r.getMessage() for r in caplog.records if r.name == "albert-proxy"]
    assert any("401" in line for line in said) and any("non gérée" in line for line in said)
    assert not [line for line in said if token in line]
    # Seuls les fichiers de la page partagée : ni l'application, ni un fichier du serveur.
    for path in ("assets/index-abc123.js", "index.html", "share.html", "..%2Findex.html", "%00"):
        assert visitor.get("/share/static/" + path).status_code == 404, path
    assert proxy.sent == []


def test_l_adresse_publique_des_liens_se_regle(pages, monkeypatch):
    a = pages()
    a.put("/ui/conversations/c1", json=conv())
    assert share(a)["url"].startswith("/share/")
    monkeypatch.setattr(shares, "PUBLIC_URL", "https://partage.exemple.fr")
    assert listed(a)["url"].startswith("https://partage.exemple.fr/share/")
