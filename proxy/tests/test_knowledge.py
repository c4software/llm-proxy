"""Le graphe des connaissances : syntaxe des liens, vue du modèle et route
`/ui/knowledge/graph`, sur des bases temporaires et sans réseau."""

import sys
import time

import pytest
from fastapi.testclient import TestClient

from fakes import bearer, rendu
from llm_proxy import app, tools
from llm_proxy.access import auth
from llm_proxy.core import identity
from llm_proxy.storage import conversations, memories, solutions
from llm_proxy.tools import knowledge, memory, solution


@pytest.fixture(autouse=True)
def base(monkeypatch, tmp_path):
    monkeypatch.setattr(memories, "DB_PATH", str(tmp_path / "memory.db"))
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    monkeypatch.setattr(solution, "ENABLED", True)


def note(owner, path, content, **kwargs):
    memories.write(owner, path, content, **kwargs)


def saved(owner="a", title="Solution", replaces=""):
    return solutions.create(owner, {
        "title": title, "problem": "problème", "result": "résultat",
        "steps": [{"kind": "cause", "text": "cause"}], "replaces": replaces,
    })["id"]


def view(owner, path, **args):
    return rendu(memory.TOOL.run({"command": "view", "path": path, **args},
                                 tools.Call(client=owner))).text


def ids(data, kind):
    return [node for node in data["nodes"] if node["kind"] == kind]


# ── syntaxe et graphe ───────────────────────────────────────────────────

def test_liens_chemins_alias_casse_ambigu_manquant_et_code():
    note("a", "/memories/projets/alpha.md", "cible")
    note("a", "/memories/autres/alpha.md", "autre")
    sid = saved()
    note("a", "/memories/source.md", f"""[[PROJETS/ALPHA]] [[projets/alpha.md|Alpha]]
[[alpha]] [[absent]] [[ABSENT]] [[source]] [[solution:{sid}]]
`[[inline]]`
```bash
[[code-bloc]]
[[fenced]]
```
""")
    data = knowledge.graph("a")
    links = data["links"]
    source = "note:/memories/source.md"
    assert {"source": source, "target": "note:/memories/projets/alpha.md", "kind": "note"} in links
    assert sum(link["target"] == "note:/memories/projets/alpha.md" for link in links) == 1
    ambiguous = [link for link in links if link["kind"] == "ambiguous"]
    assert len(ambiguous) == 1
    assert ambiguous[0]["candidates"] == [
        "/memories/autres/alpha.md", "/memories/projets/alpha.md"]
    missing = ids(data, "missing")
    assert len([n for n in missing if n["target"].casefold() == "absent"]) == 1
    assert not any(n["name"] in {"inline", "code-bloc", "fenced"} for n in missing)
    assert not any(link["target"] == source for link in links)  # soi-même
    assert {"source": source, "target": "solution:" + sid, "kind": "solution"} in links
    assert all("content" not in node for node in data["nodes"])
    out = view("a", "/memories/source.md")
    assert "  ambiguous: alpha (2 candidates)" in out
    assert "  missing: absent" in out


def test_un_nom_avec_un_point_essaie_aussi_une_extension():
    note("a", "/memories/v1.2.md", "cible")
    note("a", "/memories/source.md", "[[v1.2]]")
    data = knowledge.graph("a")
    assert {"source": "note:/memories/source.md",
            "target": "note:/memories/v1.2.md", "kind": "note"} in data["links"]


def test_seule_la_derniere_extension_est_ajoutee():
    note("a", "/memories/notes.md", "cible")
    note("a", "/memories/notes.2026.md", "autre")
    note("a", "/memories/source.md", "[[notes]]")
    data = knowledge.graph("a")
    assert {"source": "note:/memories/source.md",
            "target": "note:/memories/notes.md", "kind": "note"} in data["links"]
    assert not any(link["kind"] == "ambiguous" for link in data["links"])


def test_les_formes_d_un_chemin_manquant_partagent_le_meme_noeud():
    note("a", "/memories/source.md", "[[zeta]] [[zeta.md]] [[/memories/zeta.md]]")
    data = knowledge.graph("a")
    missing = [node for node in ids(data, "missing") if "zeta" in node["target"]]
    assert len(missing) == 1
    assert len([link for link in data["links"] if link["target"] == missing[0]["id"]]) == 1


def test_un_code_en_ligne_ne_traverse_pas_une_ligne_vide():
    note("a", "/memories/b.md", "cible")
    note("a", "/memories/source.md",
         "la touche ` du clavier\n\n[[b]]\n\nencore ` ici")
    data = knowledge.graph("a")
    assert {"source": "note:/memories/source.md",
            "target": "note:/memories/b.md", "kind": "note"} in data["links"]


def test_corrections_et_doublons_ne_creent_pas_de_boucle():
    old = saved(title="Ancienne")
    new = saved(title="Nouvelle", replaces=old)
    note("a", "/memories/n.md", f"[[solution:{old}]] [[solution:{old}]]")
    data = knowledge.graph("a")
    corrections = [link for link in data["links"] if link["kind"] == "correction"]
    assert corrections == [{"source": "solution:" + new, "target": "solution:" + old,
                            "kind": "correction"}]
    assert len([link for link in data["links"] if link["kind"] == "solution"]) == 1


def test_view_ajoute_liens_et_retroliens_sans_changer_view_range():
    sid = saved()
    note("a", "/memories/cible.md", "[[source]]")
    note("a", "/memories/source.md", f"première\n[[cible]] [[manquant]] [[solution:{sid}]]")
    plain = view("a", "/memories/source.md")
    assert "     1\tpremière" in plain
    assert "  /memories/cible.md" in plain
    assert "  missing: manquant" in plain
    assert "  solution: " + sid in plain
    assert "Backlinks:\n  /memories/cible.md" in plain
    ranged = view("a", "/memories/source.md", view_range=[1, 1])
    assert ranged.startswith("/memories/source.md:\n     1\tpremière\n[lines 1-1 of 2;")
    assert "[Links]" in ranged
    # Sans aucun lien ou rétrolien, la sortie reste exactement celle d'avant.
    note("a", "/memories/isolee.md", "un\ndeux")
    assert view("a", "/memories/isolee.md") == (
        "/memories/isolee.md:\n     1\tun\n     2\tdeux")


def test_view_utilise_des_libelles_reguliers_et_indentes():
    sid = saved()
    note("a", "/memories/source.md", f"[[manquant]] [[solution:{sid}]]")
    suffix = view("a", "/memories/source.md").split("[Links]\n", 1)[1]
    assert "  missing: manquant" in suffix
    assert "  solution: " + sid in suffix
    assert "\nMISSING:" not in suffix


def test_analyse_des_accents_reste_lineaire():
    # Comptage d'opérations, pas seuil sur une durée réelle. Des runs de
    # longueurs croissantes font travailler l'ancien parcours de façon
    # quadratique ; le nouveau doit rester dans une borne linéaire large.
    parts, total, length = [], 0, 1
    while total < 10_000:
        run = "`" * length
        parts.append(run + "x")
        total += len(run) + 1
        length += 1
    content = "".join(parts)[:10_000]
    note("a", "/memories/long.md", content)
    operations = 0

    def trace(frame, event, arg):
        nonlocal operations
        if frame.f_code.co_filename == knowledge.__file__ and event == "line":
            operations += 1
        return trace

    sys.settrace(trace)
    try:
        knowledge.graph("a")
    finally:
        sys.settrace(None)
    assert operations < len(content) * 50


def test_view_ne_charge_pas_le_contenu_de_toutes_les_notes(monkeypatch):
    note("a", "/memories/source.md", "[[cible]]")
    note("a", "/memories/cible.md", "[[source]]")
    note("a", "/memories/sans-lien.md", "x" * 1000)

    def lecture_complete(_owner):
        raise AssertionError("memory view a relu toutes les notes")

    monkeypatch.setattr(memories, "contents", lecture_complete)
    out = view("a", "/memories/source.md")
    assert "  /memories/cible.md" in out
    assert "Backlinks:\n  /memories/cible.md" in out


def test_view_borne_les_lignes_ajoutees():
    note("a", "/memories/cible.md", "[[source]]")
    note("a", "/memories/source.md", "\n".join(
        [*(f"[[absent-{n}]]" for n in range(100)), "[[cible]]"]))
    out = view("a", "/memories/source.md")
    added = out.split("[Links]\n", 1)[1].splitlines()
    assert len(added) + 1 <= knowledge.MAX_LINK_LINES
    assert "Links truncated" in out
    assert "Backlinks:\n  /memories/cible.md" in out


# ── route, cloisonnement et outils ──────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(auth, "PROXY_API_KEYS", {"sk-a", "sk-b"})
    monkeypatch.setattr(memory, "ENABLED", True)
    monkeypatch.setattr(solution, "ENABLED", True)
    return TestClient(app.app)


def test_route_cloisonne_et_signale_une_solution_d_un_autre_compte(client):
    owner_a, owner_b = identity.owner("sk-a"), identity.owner("sk-b")
    own = saved(owner_a, "Solution du compte")
    other = saved(owner_b, "Titre secret")
    note(owner_a, "/memories/privée.md", f"[[solution:{other}]] [[solution:{own}]]")
    note(owner_b, "/memories/autre.md", "contenu secret")
    note(owner_b, "/memories/privée.md", "autre contenu")
    response = client.get("/ui/knowledge/graph", headers=bearer("sk-a"))
    assert response.status_code == 200
    data = response.json()
    assert sum(n.get("path") == "/memories/privée.md" for n in data["nodes"]) == 1
    assert not any(n.get("path") == "/memories/autre.md" for n in data["nodes"])
    assert not any(n.get("name") == "Titre secret" for n in data["nodes"])
    assert not any("contenu secret" in str(n) for n in data["nodes"])
    missing = [n for n in data["nodes"] if n["kind"] == "missing"
               and n["target"].casefold() == "solution:" + other]
    assert len(missing) == 1
    client.post("/ui/login", json={"key": "sk-a"})
    assert client.get("/ui/knowledge/graph").status_code == 200
    client.cookies.clear()
    assert client.get("/ui/knowledge/graph").status_code == 401


def test_route_retire_les_outils_desactives_et_un_fichier_echu(client, monkeypatch):
    owner = identity.owner("sk-a")
    sid = saved(owner)
    note(owner, "/memories/active.md", f"[[solution:{sid}]]")
    note(owner, "/memories/expiree.md", "[[active]]", expires=time.time() + 60)
    real_time = time.time
    monkeypatch.setattr(memories.time, "time", lambda: real_time() + 120)
    data = client.get("/ui/knowledge/graph", headers=bearer("sk-a")).json()
    assert not any(n.get("path") == "/memories/expiree.md" for n in data["nodes"])
    assert not any(link["source"] == "note:/memories/expiree.md" for link in data["links"])

    monkeypatch.setattr(memory, "ENABLED", False)
    data = client.get("/ui/knowledge/graph", headers=bearer("sk-a")).json()
    assert not ids(data, "note") and not ids(data, "missing")
    assert ids(data, "solution")
    monkeypatch.setattr(solution, "ENABLED", False)
    assert client.get("/ui/knowledge/graph", headers=bearer("sk-a")).status_code == 404
    monkeypatch.setattr(memory, "ENABLED", True)
    data = client.get("/ui/knowledge/graph", headers=bearer("sk-a")).json()
    assert ids(data, "note") and not ids(data, "solution")
    assert not any(link["kind"] in {"solution", "correction"} for link in data["links"])
