"""L'activité en direct (upstream/activity.py, ui/activity_routes.py) : la
source de chaque requête, ce qu'un compte en voit et ce qu'un admin en
voit, la fenêtre glissante, jamais de contenu."""

import gc
import json

import pytest

from fakes import KEY, FakeUpstream, admin_and_user, bearer, chat, chat_doc, connect, \
    everywhere, login
from llm_proxy.access import fairshare
from llm_proxy.access.auth import account_owner
from llm_proxy.core.identity import owner as digest
from llm_proxy.storage import tasks
from llm_proxy.ui import dashboard
from llm_proxy.upstream import activity

ANSWER = {"role": "assistant", "content": "Réponse."}
API_BODY = {"model": "essai/qwen", "messages": [{"role": "user", "content": "Secret client"}]}


@pytest.fixture(autouse=True)
def fresh():
    activity.clear()
    yield
    activity.clear()


def answers(n):
    return [FakeUpstream(chat_doc(ANSWER, "stop", 10, 2)) for _ in range(n)]


def test_un_compte_voit_ses_requetes_par_source_et_du_proxy_des_nombres(ui):
    """La page et l'API d'un même client sont deux sources ; les requêtes
    d'un autre client, finies ou en cours, ne comptent que dans les totaux,
    sans nom."""
    login(ui)
    class Call:
        pass
    hanging = Call()
    token = fairshare.CLIENT.set(digest("sk-bob"))
    try:
        activity.begin(hanging, "essai/autre", "essai")
    finally:
        fairshare.CLIENT.reset(token)
    ui.replies = answers(3)
    assert chat(ui, stream=False).status_code == 200
    for key in (KEY, "sk-bob"):
        r = ui.client.post("/v1/chat/completions", json=API_BODY, headers=bearer(key))
        assert r.status_code == 200, key
    got = ui.client.get("/ui/activity").json()
    assert got["admin"] is False and got["window_seconds"] == activity.WINDOW
    assert sorted((r["source"], r["requests"], r["tokens"]) for r in got["recent"]) == \
        [("api", 1, 12), ("page", 1, 12)]
    assert all("account" not in r for r in got["recent"])
    assert got["running"] == [], "la requête en cours de bob n'est pas montrée"
    assert {k: got["totals"][k] for k in ("running", "requests", "tokens", "accounts")} == \
        {"running": 1, "requests": 3, "tokens": 36, "accounts": 2}
    assert "Secret" not in json.dumps(got) and "autre" not in json.dumps(got)
    del hanging


def test_un_admin_voit_chaque_compte_nomme_et_ses_taches_sans_consigne(idp, monkeypatch):
    everywhere(monkeypatch, dashboard, "UI_CHAT", True)
    alice, bob, bob_id = admin_and_user(idp)
    idp.replies = answers(1)
    r = bob.post("/ui/chat/completions", json={**API_BODY, "stream": False})
    assert r.status_code == 200, r.text
    tasks.create(account_owner(bob_id), {"conversation": "c" * 16, "prompt": "Consigne secrète",
                                         "model": "essai/qwen", "minutes": 5,
                                         "account": bob_id})
    seen = alice.get("/ui/activity").json()
    assert seen["admin"] is True
    assert [(r["account"], r["source"], r["model"], r["backend"]) for r in seen["recent"]] == \
        [("bob@example.org", "page", "essai/qwen", "essai")]
    assert [(t["account"], t["model"], t["rounds"]) for t in seen["tasks"]] == \
        [("bob@example.org", "essai/qwen", 0)]
    assert "secrète" not in json.dumps(seen) and "Secret" not in json.dumps(seen)
    own = bob.get("/ui/activity").json()
    assert own["admin"] is False and [t["model"] for t in own["tasks"]] == ["essai/qwen"]
    assert "account" not in own["recent"][0] and "account" not in own["tasks"][0]
    carol = connect(idp, "carol", "carol@example.org")
    carol_id = carol.get("/ui/session").json()["account"]["id"]
    assert alice.patch(f"/ui/users/{carol_id}", json={"role": "user"}).status_code == 200
    other = carol.get("/ui/activity").json()
    assert other["recent"] == [] and other["tasks"] == [] and other["totals"]["requests"] == 1


def test_sur_un_proxy_ouvert_tout_est_montre_erreurs_comprises(proxy):
    proxy.replies = answers(1) + [FakeUpstream(b'{"error": {"message": "panne"}}', 500)]
    assert proxy.client.post("/v1/chat/completions", json=API_BODY).status_code == 200
    assert proxy.client.post("/v1/chat/completions", json=API_BODY).status_code == 500
    got = proxy.client.get("/ui/activity").json()
    assert got["admin"] is True
    assert [(r["account"], r["source"], r["requests"], r["errors"]) for r in got["recent"]] == \
        [("proxy ouvert", "api", 2, 1)]
    assert (got["totals"]["requests"], got["totals"]["errors"]) == (2, 1)


def test_en_cours_puis_dans_la_fenetre_puis_oubliee():
    """Une requête est en cours jusqu'à sa fin, puis compte WINDOW secondes ;
    une requête abandonnée sans fin (son objet disparu) ne reste pas en cours."""
    class Call:
        pass
    done, lost = Call(), Call()
    activity.begin(done, "essai/m", "essai")
    activity.begin(lost, "essai/m", "essai")
    assert len(activity.running()) == 2
    activity.end(done, 200, 7)
    del lost
    gc.collect()
    assert activity.running() == []
    [d] = activity.recent()
    assert (d.entry.model, d.tokens, d.status) == ("essai/m", 7, 200)
    assert activity.recent(d.ended + activity.WINDOW + 1) == []
