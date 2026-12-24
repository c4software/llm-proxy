"""Les profils du chat de la page (storage/profiles.py) par leurs routes
sous /ui, cloisonnés par compte. Sur une base temporaire."""

import pytest
from fastapi.testclient import TestClient

from fakes import bearer, everywhere

from llm_proxy import app as A
from llm_proxy.access import auth
from llm_proxy.storage import conversations, profiles
from llm_proxy.ui import dashboard

CODE = {"name": "Code", "model": "essai/m", "system": "Réponds en français.", "reasoning": "medium",
        "temperature": 0.2, "tools": ["repository", "mcp:forge"], "device": ["linux"]}


@pytest.fixture
def ask(monkeypatch, tmp_path):
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    everywhere(monkeypatch, dashboard, "UI_CHAT", True)
    monkeypatch.setattr(auth, "PROXY_API_KEYS", frozenset({"sk-a", "sk-b"}))
    client = TestClient(A.app)
    return lambda method, path="", key="sk-a", **kw: client.request(
        method, "/ui/profiles" + path, headers=bearer(key), **kw)


def test_un_profil_se_cree_se_remplace_et_se_supprime(ask):
    assert ask("PUT", "/p1", json={**CODE, "ignoré": 1}).json() == {"id": "p1", **CODE}
    ask("PUT", "/p2", json={**CODE, "name": "  au  net ", "temperature": None, "tools": []})
    assert [p["name"] for p in ask("GET").json()["data"]] == ["au net", "Code"], "par nom"
    ask("PUT", "/p1", json={**CODE, "name": "code", "model": "autre/m"})
    assert ask("GET").json()["data"][1] == {"id": "p1", **CODE, "name": "code", "model": "autre/m"}
    taken = ask("PUT", "/p2", json=CODE)
    assert taken.status_code == 400 and "déjà ce nom" in taken.json()["error"]["message"]
    assert ask("DELETE", "/p1").json() == {"id": "p1", "deleted": True}
    assert ask("DELETE", "/p1").json()["deleted"] is False


def test_un_compte_ne_voit_ni_ne_touche_les_profils_d_un_autre(ask):
    ask("PUT", "/p1", json=CODE)
    assert ask("GET", key="sk-b").json()["data"] == []
    assert ask("DELETE", "/p1", key="sk-b").json()["deleted"] is False
    # Le même identifiant, le même nom : les siens.
    assert ask("PUT", "/p1", key="sk-b", json={**CODE, "system": "b"}).status_code == 200
    assert ask("GET").json()["data"] == [{"id": "p1", **CODE}]


def test_un_profil_mal_forme_ou_de_trop_est_refuse(ask, monkeypatch):
    for bad in ({"name": " "}, {"model": None}, {"system": 3}, {"system": "x" * 100_001},
                {"reasoning": "énorme"}, {"temperature": 2.1}, {"temperature": True}, {"temperature": "1"},
                {"tools": "web"}, {"tools": [""]}, {"device": None}, {"device": ["x"] * 201}):
        assert ask("PUT", "/p1", json=CODE | bad).status_code == 400, bad
    assert ask("PUT", "/p1", json=[CODE]).status_code == 400
    assert ask("PUT", "/a.b", json=CODE).status_code == 400
    assert ask("PUT", "/p1", content="{}").status_code == 415
    assert ask("GET").json()["data"] == []
    monkeypatch.setattr(profiles, "MAX_PROFILES", 1)
    assert ask("PUT", "/p1", json=CODE).status_code == 200
    assert ask("PUT", "/p1", json=CODE).status_code == 200, "le remplacer reste permis"
    assert ask("PUT", "/p2", json={**CODE, "name": "deux"}).status_code == 413


def test_sans_chat_pas_de_profils(ask, monkeypatch):
    everywhere(monkeypatch, dashboard, "UI_CHAT", False)
    for method, path in (("GET", ""), ("PUT", "/p1"), ("DELETE", "/p1")):
        assert ask(method, path, json=CODE).status_code == 404, method
