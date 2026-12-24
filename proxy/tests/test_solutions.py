"""Les solutions gardées : l'outil `solution` (tools/solution.py), en ajout
et en lecture seulement, son magasin cloisonné par compte
(storage/solutions.py), par /mcp et /v1/tools, et les routes de la page
(ui/solution_routes.py). Sur une base temporaire (conftest)."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from fakes import bearer, go, rendu, rpc
from llm_proxy import app, tools
from llm_proxy.access import auth
from llm_proxy.core.settings import INCOGNITO
from llm_proxy.exposure import mcp_server
from llm_proxy.storage import conversations, solutions
from llm_proxy.tools import solution

DNS = {"title": "DNS cassé dans un conteneur", "problem": "getaddrinfo EAI_AGAIN au démarrage",
       "steps": [{"kind": "hypothesis", "text": "Le réseau est coupé."},
                 {"kind": "dead_end", "text": "ping par IP : passe."},
                 {"kind": "hypothesis", "text": "Aucun serveur DNS.", "after": [0]},
                 {"kind": "cause", "text": "resolv.conf vide.", "after": [2, 3]}],
       "result": "Donner un DNS au démon ; vérifié par nslookup."}


def sol(owner="a", model="", **args) -> tools.Result:
    return rendu(solution.TOOL.run(args, tools.Call(client=owner, model=model)))


def code(owner="a", **args) -> str | None:
    """Le code d'un échec prévu ; None pour un succès."""
    try:
        solution.execute(tools.Call(client=owner), args)
    except tools.ToolError as exc:
        return exc.code
    return None


def saved(owner="a", **fields) -> str:
    """Garde une solution → son identifiant, lu dans le texte rendu."""
    text = sol(owner, command="save", **{**DNS, **fields}).text
    return re.match(r"Solution saved: (\w+) ", text).group(1)


# ── l'outil ─────────────────────────────────────────────────────────────

def test_une_solution_gardee_se_relit_en_entier():
    assert "No solution saved yet" in sol(command="search").text
    text = sol(model="essai/m", command="save", **DNS).text
    sid = re.match(r"Solution saved: (\w+) ", text).group(1)
    got = sol(command="read", id=sid).text
    assert all(DNS[k] in got for k in ("title", "problem", "result")) and "essai/m" in got
    # Les étapes numérotées, et d'où vient celle qui ne suit pas la précédente.
    assert got.split("\n")[-3:] == ["2. [dead_end] ping par IP : passe.",
                                    "3. [hypothesis, after the problem] Aucun serveur DNS.",
                                    "4. [cause, after 2, 3] resolv.conf vide."]


def test_la_recherche_classe_par_mots_trouves_puis_par_date():
    dns, port = saved(), saved(title="Port déjà pris", problem="EADDRINUSE au démarrage")
    # Sans mot : toutes, la plus récente d'abord.
    listing = sol(command="search").text
    assert listing.index(port) < listing.index(dns)
    # Sans casse ni accents, dans tous les champs ; le plus de mots d'abord.
    found = sol(command="search", query="demarrage CASSE nslookup RESOLV.conf").text
    assert found.index(dns) < found.index(port)
    found = sol(command="search", query="eaddrinuse").text
    assert port in found and dns not in found
    # L'erreur collée telle quelle : sa ponctuation ne compte pas.
    assert dns in sol(command="search", query="«EAI_AGAIN»: (getaddrinfo),").text
    assert "No saved solution matches" in sol(command="search", query="kubernetes").text


def test_la_recherche_dit_ce_qu_elle_ne_montre_pas(monkeypatch):
    monkeypatch.setattr(solution, "MAX_FOUND", 1)
    saved(), saved()
    assert "[1 of 2;" in sol(command="search").text


def test_rien_ne_modifie_ni_ne_supprime_une_solution():
    """Ni commande pour cela, ni `save` sur l'identifiant d'une autre."""
    sid = saved()
    before = sol(command="read", id=sid).text
    for command in ("edit", "update", "delete", "str_replace", None, ["save"]):
        assert code(command=command, id=sid, **DNS) == "invalid_input", command
    assert saved(id=sid, title="Autre titre") != sid
    assert sol(command="read", id=sid).text == before


def test_une_correction_prend_la_place_de_la_solution_corrigee():
    """La recherche de l'outil rend la correction, même sur les mots de
    l'ancienne ; celle-ci se lit encore, et dit par quoi elle est remplacée."""
    fixed = {"title": "Relais DNS", "problem": "P", "result": "R", "steps": [{"kind": "cause", "text": "C"}]}
    old = saved()
    new = saved(**fixed, replaces=old)
    for args in ({}, {"query": "nslookup"}):
        found = sol(command="search", **args).text
        assert new in found and old not in found, args
    before, after = (sol(command="read", id=sid).text for sid in (old, new))
    assert new in before and old in after
    # Seule la dernière en date est à appliquer.
    assert solution.APPLY in after and solution.APPLY not in before
    # La page montre les deux, et laquelle est remplacée.
    assert {s["id"]: s["replaced"] for s in solutions.search("a", "")[0]} == {old: True, new: False}

    # Corriger l'ancienne, c'est corriger celle qui la remplace.
    last = saved(**fixed, replaces=old)
    assert solutions.get("a", last)["replaces"]["id"] == new
    # Une correction supprimée : la chaîne tient, puis l'ancienne revient.
    solutions.delete("a", new)
    assert solutions.get("a", last)["replaces"]["id"] == old
    assert old not in sol(command="search", query="nslookup").text
    solutions.delete("a", last)
    assert old in sol(command="search", query="nslookup").text
    assert solutions.get("a", old)["replaced_by"] is None


def test_des_corrections_mal_chainees_ne_bloquent_rien():
    """Une base restaurée peut porter ce que `save` ne fait pas : deux
    corrections d'une même solution (la plus récente vaut), ou une boucle."""
    def link(sid, to):
        conversations.run(lambda c: c.execute("UPDATE solutions SET replaces = ? WHERE id = ?", (to, sid)))
    old, first, second = saved(), saved(title="un"), saved(title="deux")
    link(first, old), link(second, old)
    assert solutions.get("a", old)["replaced_by"]["id"] == second
    found = sol(command="search", query="nslookup").text
    assert second in found and old not in found

    link(old, second)
    assert solutions.get("a", old)["title"] == DNS["title"]
    assert "deux" in sol(command="search").text
    # Restée seule de sa boucle, elle ne se remplace pas elle-même.
    link(first, ""), link(old, second), link(second, old)
    assert solutions.delete("a", second)
    assert solutions.get("a", old)["replaces"] is None
    assert not any(s["replaced"] for s in solutions.search("a", "")[0] if s["id"] == old)


def test_une_correction_designe_une_solution_du_compte():
    other = saved("b")
    for bad in ("absent", "../x", 3, other):
        assert code(command="save", **DNS, replaces=bad) == "invalid_input", bad
    # Un argument facultatif rempli à vide par le modèle : pas une correction.
    for empty in ("", None):
        assert solutions.get("a", saved(replaces=empty))["replaces"] is None, empty


def test_les_relectures_par_un_modele_se_comptent():
    """Celles de l'outil, pas celles de la page, ni d'une conversation
    incognito, ni d'un autre compte."""
    sid = saved()
    assert (solutions.get("a", sid)["reads"], solutions.get("a", sid)["last_read"]) == (0, None)
    sol(command="read", id=sid), sol(command="read", id=sid), sol("b", command="read", id=sid)
    token = INCOGNITO.set(True)
    try:
        sol(command="read", id=sid)
    finally:
        INCOGNITO.reset(token)
    got = solutions.get("a", sid)
    assert got["reads"] == 2 and got["last_read"] >= got["created"]
    assert solutions.search("a", "")[0][0]["reads"] == 2


def test_une_base_d_avant_les_corrections_garde_ses_solutions():
    def old(c):
        c.execute("""CREATE TABLE solutions (
            owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
            problem TEXT NOT NULL, steps TEXT NOT NULL, result TEXT NOT NULL,
            model TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY (owner, id))""")
        c.execute("INSERT INTO solutions VALUES ('a', 'ancienne', 'T', 'P', ?, 'R', '', 1)",
                  (json.dumps([{"kind": "cause", "text": "C", "after": [0]}]),))
    conversations.run(old)
    got = solutions.get("a", "ancienne")
    assert (got["title"], got["reads"], got["replaces"]) == ("T", 0, None)
    assert "ancienne" in sol(command="read", id=saved(replaces="ancienne")).text


def test_save_refuse_un_champ_absent_ou_trop_long(monkeypatch):
    monkeypatch.setattr(solutions, "MAX_CHARS", 1000)
    step = {"kind": "check", "text": "x"}
    for bad in ({"title": " "}, {"problem": None}, {"result": 3}, {"steps": None}, {"steps": []},
                {"steps": ["x"]}, {"steps": [{**step, "text": ""}]},
                {"steps": [{**step, "kind": "autre"}]}, {"steps": [step] * (solutions.MAX_STEPS + 1)},
                {"title": "x" * (solutions.MAX_TITLE + 1)}, {"steps": [{**step, "text": "x" * 1000}]}):
        assert code(command="save", **{**DNS, **bad}) == "invalid_input", bad
    assert code(command="search", query=["x"]) == "invalid_input"
    for sid in (None, "../x", "absent"):
        assert code(command="read", id=sid) == "not_accessible", sid


def test_les_etapes_forment_un_graphe_sans_cycle():
    """`after` ne cite que des étapes précédentes ; absent, la précédente."""
    step = {"kind": "check", "text": "x"}
    for after in ([2], [3], [-1], [True], ["1"], 1):
        assert code(command="save", **{**DNS, "steps": [step, {**step, "after": after}]}) \
            == "invalid_input", after
    sid = saved(steps=[step, step, {**step, "after": []}, {**step, "after": [3, 1, 3]}])
    assert [s["after"] for s in solutions.get("a", sid)["steps"]] == [[0], [1], [0], [1, 3]]


def test_une_lecture_coupee_garde_le_resultat(monkeypatch):
    """[tools].max_result_chars coupe la fin : des étapes, ni le résultat ni
    le rappel de l'appliquer."""
    monkeypatch.setattr(tools, "MAX_RESULT_CHARS", 1000)
    sid = saved(steps=[{"kind": "check", "text": "x" * 100}] * 12)
    hosted = tools.Hosted([solution.TOOL])
    text = go(hosted.run("solution", json.dumps({"command": "read", "id": sid}), 0, client="a")).text
    assert text.endswith("[truncated]") and DNS["result"] in text and solution.APPLY in text


def test_la_borne_est_par_compte(monkeypatch):
    monkeypatch.setattr(solutions, "MAX_PER_USER", 1)
    saved("a")
    assert code("a", command="save", **DNS) == "failed"
    assert code("b", command="save", **DNS) is None


def test_incognito_ne_garde_rien_mais_relit():
    sid = saved()
    token = INCOGNITO.set(True)
    try:
        assert sol(command="save", **DNS).error == "unavailable"
        assert "resolv.conf vide" in sol(command="read", id=sid).text
    finally:
        INCOGNITO.reset(token)
    assert solutions.search("a", "", 10)[1] == 1


# ── par le proxy : /mcp, /v1/tools, /ui ─────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    """L'application, deux clés, le serveur MCP et l'outil `solution` actifs."""
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-a", "sk-b"])
    monkeypatch.setattr(mcp_server, "ENABLED", True)
    monkeypatch.setattr(solution, "ENABLED", True)
    return TestClient(app.app)


def mcp(client, key, **args) -> dict:
    return rpc(client, "tools/call", {"name": "solution", "arguments": args},
               headers=bearer(key)).json()["result"]


def test_un_client_mcp_garde_et_un_autre_du_meme_compte_relit(client):
    listed = rpc(client, "tools/list", headers=bearer("sk-a")).json()["result"]["tools"]
    assert "solution" in [t["name"] for t in listed]
    text = mcp(client, "sk-a", command="save", **DNS)["content"][0]["text"]
    read = {"command": "read", "id": re.match(r"Solution saved: (\w+) ", text).group(1)}
    r = client.post("/v1/tools/solution", headers=bearer("sk-a"), json=read)
    assert "resolv.conf vide" in r.json()["result"]
    # Une autre clé : ni par l'identifiant, ni par la recherche.
    assert mcp(client, "sk-b", **read)["isError"] is True
    r = client.post("/v1/tools/solution", headers=bearer("sk-b"),
                    json={"command": "search", "query": "DNS"})
    assert DNS["title"] not in r.json()["result"]


def test_la_page_lit_et_supprime_les_solutions_du_compte_seulement(client):
    text = mcp(client, "sk-a", command="save", **DNS)["content"][0]["text"]
    sid = re.match(r"Solution saved: (\w+) ", text).group(1)
    url = f"/ui/solutions/{sid}"
    client.post("/ui/login", json={"key": "sk-b"})
    assert client.get("/ui/solutions").json()["solutions"] == []
    assert client.get(url).status_code == 404
    assert client.delete(url).json() == {"id": sid, "deleted": False}

    client.cookies.clear()
    client.post("/ui/login", json={"key": "sk-a"})
    assert client.get("/ui/session").json()["solutions"] is True
    d = client.get("/ui/solutions").json()
    assert [s["title"] for s in d["solutions"]] == [DNS["title"]] and d["max"] == solutions.MAX_PER_USER
    assert client.get("/ui/solutions", params={"q": "kubernetes"}).json()["solutions"] == []
    got = client.get(url).json()["solution"]
    assert [got[k] for k in ("title", "problem", "result")] == [
        DNS[k] for k in ("title", "problem", "result")]
    # Ce que la page dessine : chaque étape, sa nature et d'où elle découle.
    assert [(s["kind"], s["after"]) for s in got["steps"]] == [
        ("hypothesis", [0]), ("dead_end", [1]), ("hypothesis", [0]), ("cause", [2, 3])]
    # Rien ne la modifie : ni PUT, ni PATCH, ni POST.
    for method in ("PUT", "PATCH", "POST"):
        client.request(method, url, json={**DNS, "title": "Autre"})
    assert client.get(url).json()["solution"] == got
    assert client.delete(url).json() == {"id": sid, "deleted": True}
    assert client.get(url).status_code == 404


def test_routes_fermees_sans_cle_ou_outil_inactif(client, monkeypatch):
    routes = [("GET", "/ui/solutions"), ("GET", "/ui/solutions/x"), ("DELETE", "/ui/solutions/x")]
    for method, url in routes:
        assert client.request(method, url).status_code == 401, (method, url)
    monkeypatch.setattr(solution, "ENABLED", False)
    for method, url in routes:
        assert client.request(method, url, headers=bearer("sk-a")).status_code == 404, (method, url)
