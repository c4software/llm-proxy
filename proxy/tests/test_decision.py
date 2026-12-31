"""L'onglet Décision (ui/decision_routes.py) : les modèles de décision que
voit un compte, et sa demande relayée à /v1/systemone."""

import json

import httpx2

from fakes import FakeUpstream, admin_and_user
from llm_proxy.access import auth
from llm_proxy.upstream import backends, catalog, relaying

DECISION = {"input_modalities": ["text", "image"], "output_modalities": ["decisions"]}
CHAT = {"input_modalities": ["text"], "output_modalities": ["text"]}
BODY = {"model": "essai/juge", "state": {"ticket": "Paiement refusé"},
        "questions": {"q1": {"type": "noul", "instructions": "Est-ce urgent ?"}}}


def serve(monkeypatch, data, status=200):
    """Le backend « essai » sert ce catalogue."""
    b = backends.BACKENDS["essai"]
    monkeypatch.setattr(b, "client", httpx2.AsyncClient(
        base_url=b.url, transport=httpx2.MockTransport(
            lambda request: httpx2.Response(status, json={"data": data}))))


def test_seuls_les_modeles_de_decision_permis_sont_proposes(idp, monkeypatch):
    """Un modèle de conversation n'y est pas, un modèle interdit au compte
    non plus, et sa demande y est refusée."""
    serve(monkeypatch, [{"id": "juge", "architecture": DECISION},
                        {"id": "prive", "architecture": DECISION},
                        {"id": "bavard", "architecture": CHAT}])
    alice, bob, bob_id = admin_and_user(idp)
    alice.patch(f"/ui/users/{bob_id}", json={"models": ["essai/juge"]})
    assert alice.get("/ui/decision").json() == {"models": ["essai/juge", "essai/prive"]}
    assert bob.get("/ui/decision").json() == {"models": ["essai/juge"]}
    r = bob.post("/ui/decision", json={**BODY, "model": "essai/prive"})
    assert r.status_code == 403 and idp.sent == [], r.text


def test_sans_modele_de_decision_la_liste_est_vide(proxy, monkeypatch):
    """Aucun n'est servi, ou le backend est en panne : pas une erreur."""
    for case, status in (([{"id": "bavard", "architecture": CHAT}], 200), ([], 500)):
        catalog.forget()
        serve(monkeypatch, case, status)
        r = proxy.client.get("/ui/decision")
        assert (r.status_code, r.json()) == (200, {"models": []}), status


def test_la_demande_part_telle_quelle_a_systemone(proxy, monkeypatch):
    """Relayée à /v1/systemone et comptée à cette route ; refusée sans corps
    JSON (une page tierce ne dépense pas) et sans clé."""
    paths = []
    send = relaying.send_upstream

    async def spied(call, request, path, body):
        paths.append(path)
        return await send(call, request, path, body)
    monkeypatch.setattr(relaying, "send_upstream", spied)
    answered = json.dumps({"answers": {"q1": {"type": "noul", "noul": 0.9}},
                           "usage": {"input_tokens": 40}}).encode()
    proxy.replies = [FakeUpstream(answered)]
    r = proxy.client.post("/ui/decision", json=BODY)
    assert (r.status_code, r.content) == (200, answered)
    assert paths == ["v1/systemone"] and proxy.sent == [{**BODY, "model": "juge"}]
    assert proxy.lines[0][3] == "/v1/systemone"

    r = proxy.client.post("/ui/decision", content=json.dumps(BODY),
                          headers={"content-type": "text/plain"})
    assert r.status_code == 415, r.text
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-client"])
    assert proxy.client.post("/ui/decision", json=BODY).status_code == 401
    assert proxy.client.get("/ui/decision").status_code == 401
    assert len(proxy.sent) == 1
