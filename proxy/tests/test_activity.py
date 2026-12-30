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
    idp.replies = [FakeUpstream(json.dumps({
        **json.loads(chat_doc(ANSWER, "stop", 10, 2)),
        "timings": {"predicted_n": 100, "predicted_ms": 2000}}).encode())]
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
    assert [len(x["speeds"]) for x in (seen, own, other)] == [1, 1, 0]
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


def test_les_vitesses_par_modele_et_par_minute(proxy):
    """Les mesures du backend (`timings`), à défaut la durée du flux ; un
    tour trop court ne compte pas, un client ne voit que les siennes."""
    timings = {"prompt_n": 3000, "prompt_ms": 1500.0, "predicted_n": 100, "predicted_ms": 2000.0}
    doc = {**json.loads(chat_doc(ANSWER, "stop", 3000, 100)), "timings": timings}
    raw = json.dumps(doc).encode()
    proxy.replies = [FakeUpstream(raw), FakeUpstream(chat_doc(ANSWER, "stop", 10, 100)),
                     FakeUpstream(json.dumps({**doc, "timings": {**timings, "prompt_n": 20,
                                                                 "predicted_n": 3}}).encode())]
    for _ in range(3):
        assert proxy.client.post("/v1/chat/completions", json=API_BODY).status_code == 200
    [got] = proxy.client.get("/ui/activity").json()["speeds"]
    assert got["model"] == "essai/qwen" and len(got["prefill"]) == len(got["generation"]) == 15
    assert {v for v in got["prefill"] if v} == {2000.0}
    assert {v for v in got["generation"] if v} == {50.0}


def test_une_vitesse_couvre_les_minutes_de_sa_reponse():
    class Call:
        pass
    call = Call()
    activity.begin(call, "essai/m", "essai")
    now = 100_000 * 60 + 30.0
    pace = activity.Pace(call)
    raw = b'data: {"choices": [], "timings": {"predicted_n": 3600, "predicted_ms": 90000}}\n\n'
    for i in range(0, len(raw), 5):
        pace.feed(raw[i:i + 5])
    pace.end(now)
    slow = activity.Pace(call)              # sans mesures : la durée du flux
    slow.end(now, 200, 10.0)
    short = activity.Pace(call)
    short.end(now, 200, 0.1)
    # 40 tok/s sur 90 s ; la dernière minute, 30 s à 40 et 10 s à 20.
    assert activity.speeds(now) == {"essai/m": {"generation": [None] * 13 + [40.0, 35.0]}}
    assert activity.speeds(now, "autre") == {}
    assert activity.speeds(now + activity.WINDOW + 60) == {}


def test_des_mesures_a_chaque_morceau_ou_aberrantes():
    class Call:
        pass
    call = Call()
    activity.begin(call, "essai/m", "essai")
    now = 100_000 * 60 + 30.0

    def turn(*objs, tail=b""):
        activity._phases.clear()
        pace = activity.Pace(call)
        pace.feed(b"".join(b'data: {"timings": %s}\n\n' % o for o in objs) + tail)
        pace.end(now)
        return activity.speeds(now).get("essai/m", {}).get("generation", [None])[-1]

    good = b'{"predicted_n": 100, "predicted_ms": 2000}'
    assert turn(b'{"predicted_n": 1, "predicted_ms": 5000}', good) == 50.0
    assert turn(good, tail=b'data: {"timings": {"predicted_n": 1') == 50.0
    for n, ms in ((b"100", b"9" * 400), (b"100", b"Infinity"), (b"100", b"NaN"),
                  (b"9" * 400, b"2000"), (b"100", b"1e-12"), (b'"x"', b"null")):
        assert turn(b'{"predicted_n": %s, "predicted_ms": %s}' % (n, ms)) is None
    assert turn(b'{"a":' * 20_000) is None
    # Un objet à cheval sur deux gros morceaux d'une réponse non streamée.
    pace = activity.Pace(call)
    raw = b"x" * 65_500 + b'"timings": ' + good
    pace.feed(raw[:65_536])
    pace.feed(raw[65_536:])
    assert pace.timings["predicted_n"] == 100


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
