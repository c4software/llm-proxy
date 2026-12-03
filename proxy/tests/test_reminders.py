"""Les rappels (core/cron.py, storage/reminders.py, tools/reminder.py,
ui/reminder_turn.py, ui/reminder_routes.py) : le cron et son fuseau, le
magasin cloisonné par compte, l'outil, le déclenchement mené par le proxy
et les routes de la page. Sans réseau : le backend
(relaying.send_upstream) et l'envoi sortant (net.post) sont remplacés ;
l'horloge du déclenchement (reminder_turn.now) est posée par le test."""

import asyncio
import contextvars
import datetime as dt
import json
import time
from pathlib import Path

import pytest
from starlette.requests import Request

from fakes import FakeUpstream, everywhere, go, hosted_chat

from llm_proxy.access import accounts, auth
from llm_proxy.core import cron
from llm_proxy.core.settings import CONVERSATION, INCOGNITO
from llm_proxy.core.identity import owner as digest
from llm_proxy.storage import conversations, reminders, webhooks
from llm_proxy.tools import memory, net, reminder as tool
from llm_proxy.tools import webhook as slack
from llm_proxy.tools.contract import Call, ToolError
from llm_proxy.upstream import relaying
from llm_proxy.upstream.backends import Backend
from llm_proxy.ui import chat_history, dashboard, reminder_turn, webhook_turn
from llm_proxy.ui.dashboard import chat as page_chat

PARIS = cron.zone("Europe/Paris")
T0 = dt.datetime(2026, 12, 3, 10, 0, tzinfo=PARIS).timestamp()
A = B = ""                  # les clients de sk-a et sk-b, sous le secret du test


@pytest.fixture(autouse=True)
def base(monkeypatch, tmp_path, secret_client):
    global A, B
    A, B = digest("sk-a"), digest("sk-b")
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    monkeypatch.setattr(dashboard, "UI_CHAT", True)
    monkeypatch.setattr(tool, "ENABLED", True)
    monkeypatch.setattr(tool, "UI_CHAT", True)
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-a", "sk-b"])


@pytest.fixture
def keys(monkeypatch):
    """Les clés du TOML (la fixture `proxy` les vide)."""
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-a", "sk-b"])


def at(*args) -> float:
    return dt.datetime(*args, tzinfo=PARIS).timestamp()


def new(owner=None, now=T0, **fields) -> dict:
    return reminders.create(owner or A, {"name": "R", "prompt": "Résume l'actualité.",
                                    "model": "essai/m", "tz": "Europe/Paris", **fields}, now)


def answer(text):
    return FakeUpstream(json.dumps({
        "id": "x", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}}).encode())


@pytest.fixture
def run_due(monkeypatch):
    """run_due(t) : les rappels arrivés à échéance à l'instant t, menés
    jusqu'au bout."""
    async def main():
        for task in await reminder_turn.tick():
            await task

    def at_time(when):
        monkeypatch.setattr(reminder_turn, "now", lambda: when)
        go(main())
    return at_time


# ── le cron ─────────────────────────────────────────────────────────────

def test_cron_dans_son_fuseau_et_au_changement_d_heure():
    daily = cron.parse("30 2 * * *")
    # Le 29 mars 2026, 2 h 30 n'existe pas à Paris : sautée.
    assert daily.next(at(2026, 3, 28, 12, 0), PARIS) == at(2026, 3, 30, 2, 30)
    # Le 25 octobre, 2 h 30 existe deux fois : une seule.
    first = daily.next(at(2026, 10, 24, 12, 0), PARIS)
    assert daily.next(first, PARIS) - first == 25 * 3600
    weekdays = cron.parse("0 9 * * 1-5")
    assert weekdays.next(at(2026, 12, 4, 10, 0), PARIS) == at(2026, 12, 7, 9, 0), "vendredi → lundi"
    # Jour du mois ET jour de la semaine restreints : l'un ou l'autre.
    assert cron.parse("0 0 13 * 5").next(at(2026, 12, 3, 0, 0), PARIS) == at(2026, 12, 4, 0, 0)
    # Un champ qui commence par `*` n'est pas restreint : l'un ET l'autre.
    assert cron.parse("0 0 13 * */2").next(at(2026, 12, 3, 0, 0), PARIS) == at(2026, 12, 13, 0, 0)
    assert cron.parse("*/20 8 * * *").next(at(2026, 12, 3, 8, 20), PARIS) == at(2026, 12, 3, 8, 40)
    assert cron.parse("0 0 31 2 *").next(T0, PARIS) is None


def test_cron_illisible_refuse():
    for expr in ("* * * *", "60 * * * *", "* 24 * * *", "a * * * *", "*/0 * * * *", "5-1 * * * *",
                 "*/ * * * *"):
        with pytest.raises(cron.CronError):
            cron.parse(expr)
    with pytest.raises(cron.CronError):
        cron.zone("Mars/Olympus")


# ── le magasin ──────────────────────────────────────────────────────────

def test_un_compte_ne_touche_pas_aux_rappels_d_un_autre():
    r = new(cron="0 8 * * *")
    assert reminders.list_for(B) == [] and reminders.get(B, r["id"]) is None
    assert reminders.pause(B, r["id"], True) is None
    assert reminders.delete(B, r["id"]) is False
    assert reminders.get(A, r["id"])["next"] is not None


def test_echeances_bornees():
    for fields, cas in [({}, "aucune échéance"),
                        ({"delay": 600, "cron": "0 8 * * *"}, "deux échéances"),
                        ({"delay": 10}, "moins d'une minute"),
                        ({"delay": (reminders.EXPIRE_DAYS + 1) * 86400}, "au-delà de expire_days"),
                        ({"cron": "*/5 * * * *"}, "plus souvent que min_interval_minutes"),
                        ({"cron": "0,50 0,2,4,6,8,10,11 * * *", "now": at(2026, 12, 3, 12, 0)},
                         "10 h 50 → 11 h, au 14e passage"),
                        ({"cron": "0 9 1 6 *"}, "premier passage après l'expiration"),
                        ({"cron": "0 0 31 2 *"}, "un cron qui ne vient jamais"),
                        ({"delay": 600, "tz": "Mars/Olympus"}, "fuseau inconnu")]:
        with pytest.raises(reminders.ReminderError):
            new(**fields)
            pytest.fail(cas)
    assert new(delay=600)["next"] == T0 + 600


def test_nombre_par_compte_et_nom_unique(monkeypatch):
    monkeypatch.setattr(reminders, "MAX_PER_USER", 2)
    new(name="Un", delay=600)
    with pytest.raises(reminders.ReminderError, match="already"):
        new(name="un", delay=600)
    new(name="Deux", delay=600)
    with pytest.raises(reminders.ReminderError) as exc:
        new(name="Trois", delay=600)
    assert exc.value.status == 413
    new(B, name="Un", delay=600)                      # un autre compte a les siens


def test_occurrences_manquees_n_en_font_qu_une_et_retard_tolere(monkeypatch):
    r = new(cron="0 * * * *")                         # toutes les heures
    first = r["next"]
    [(due, on_time)] = reminders.due(first + 3 * 3600 + 60)
    assert due["id"] == r["id"] and on_time is False, "3 h de retard : au-delà de grace_minutes"
    assert reminders.get(A, r["id"])["next"] == first + 4 * 3600, "la suivante, pas les manquées"
    assert reminders.due(first + 3 * 3600 + 120) == []
    monkeypatch.setattr(reminders, "GRACE", 1)          # le plus petit réglage permis
    [(_, on_time)] = reminders.due(first + 4 * 3600 + 5)
    assert on_time is True, "quelques secondes de retard de la boucle"


def test_ponctuel_disparait_apres_succes_recurrent_suspendu_apres_echecs(monkeypatch):
    once = new(name="Une fois", delay=600)
    [(r, _)] = reminders.due(T0 + 600)
    reminders.done(A, r, "", T0 + 600)
    assert reminders.get(A, once["id"]) is None
    rec = new(name="Chaque heure", cron="0 * * * *")
    t = rec["next"]
    for i in range(reminders.MAX_FAILURES):
        [(r, _)] = reminders.due(t)
        reminders.done(A, r, "panne", t)
        t += 3600
    got = reminders.get(A, rec["id"])
    assert got["next"] is None and got["failures"] == reminders.MAX_FAILURES
    assert reminders.pause(A, rec["id"], False, now=t)["next"] is not None, "repris, il repart"
    with pytest.raises(reminders.ReminderError) as exc:
        reminders.pause(A, new(name="Ponctuel", delay=900)["id"], True)
    assert exc.value.status == 409


def test_recurrent_expire_a_sa_derniere_occurrence():
    kept = new(name="Suspendu", cron="0 8 * * *")
    reminders.pause(A, kept["id"], True)
    rec = new(name="Chaque matin", cron="0 9 * * *")
    t = rec["next"]
    while (got := reminders.due(t)):
        [(r, _)] = got
        reminders.done(A, r, "", t)
        t = reminders.get(A, rec["id"])["next"] if not r["last"] else t
        if r["last"]:
            break
    assert r["last"] and t <= rec["expires"]
    assert reminders.get(A, rec["id"]) is None, "réussie, la dernière occurrence le retire"
    with pytest.raises(reminders.ReminderError) as exc:
        reminders.pause(A, kept["id"], False, now=kept["expires"] + 1)
    assert exc.value.status == 409


# ── l'outil ─────────────────────────────────────────────────────────────

def use(args, client=None, model="essai/m"):
    return go(tool.TOOL.run(args, Call(client=client or A, model=model)))


def test_outil_programme_liste_et_supprime_pour_son_compte(proxy, keys):
    got = use({"command": "create", "name": "Veille", "prompt": "Cherche les nouveautés.",
               "cron": "0 8 * * 1-5", "timezone": "Europe/Paris", "tools": ["web_search"]})
    assert "Veille" in got.text and "Europe/Paris" in got.text
    [r] = reminders.list_for(A)
    assert (r["model"], r["tools"], r["rights"], r["api_key_id"]) == ("essai/m", ["web_search"], None, A)
    assert "Veille" in use({"command": "list"}).text
    assert use({"command": "list"}, client=B).text == "No reminder."
    with pytest.raises(ToolError, match="no reminder"):
        use({"command": "delete", "name": "veille"}, client=B)
    assert "deleted" in use({"command": "delete", "name": "veille"}).text
    assert reminders.list_for(A) == []


def test_outil_refuse_hors_de_ses_conditions(proxy, keys, monkeypatch):
    create = {"command": "create", "name": "X", "prompt": "p", "delay_minutes": 5}
    with pytest.raises(ToolError, match="not available"):
        use({**create, "tools": ["reminder"]})        # un rappel n'en reçoit pas d'autre
    with pytest.raises(ToolError, match="no model"):
        use(create, model="")
    with pytest.raises(ToolError, match="exactly one"):
        use({**create, "cron": "0 8 * * *"})
    with pytest.raises(ToolError, match="`at`"):
        use({**create, "delay_minutes": None, "at": "demain matin"})
    use({**create, "name": "Gardé"})
    for var in (INCOGNITO, tool.HEADLESS):
        token = var.set(True)
        try:
            for args in (create, {"command": "list"}, {"command": "delete", "name": "Gardé"}):
                with pytest.raises(ToolError, match="incognito|own conversation"):
                    use(args)
                    pytest.fail(f"{var.name} {args['command']}")
        finally:
            var.reset(token)
    monkeypatch.setattr(auth, "PROXY_API_KEYS", [])
    with pytest.raises(ToolError, match="accounts or API keys"):
        use(create)
    assert [r["name"] for r in reminders.list_for(A)] == ["Gardé"]


def test_outil_date_locale_dans_son_fuseau(proxy, keys):
    day = (dt.datetime.now(PARIS) + dt.timedelta(days=2)).date()
    for given, expected, cas in [
            (f"{day}T09:00", dt.datetime(day.year, day.month, day.day, 9, tzinfo=PARIS), "locale"),
            (f"{day}T09:00+00:00", dt.datetime(day.year, day.month, day.day, 9, tzinfo=dt.UTC),
             "avec décalage")]:
        use({"command": "create", "name": cas, "prompt": "p", "at": given,
             "timezone": "Europe/Paris"})
        [r] = [r for r in reminders.list_for(A) if r["name"] == cas]
        assert r["next"] == expected.timestamp(), cas


def test_outil_fige_les_droits_de_la_cle_et_n_en_donne_pas_plus(monkeypatch):
    everywhere(monkeypatch, memory, "ENABLED", True)
    create = {"command": "create", "name": "X", "prompt": "p", "delay_minutes": 5}
    token = accounts.GRANTED.set(frozenset({"reminder"}))
    try:
        with pytest.raises(ToolError, match="not available"):
            tool.execute(A, {**create, "tools": ["memory"]}, Call(client=A, model="essai/m"))
        # Ni par son sortant : sans le droit `webhook`, pas d'envoi (ni la
        # liste des sortants du compte).
        monkeypatch.setattr(slack, "ENABLED", True)
        webhooks.create_out(A, {"name": "Équipe", "url": "https://chat.example/h", "tool": True})
        with pytest.raises(ToolError, match="webhook tool is not available") as exc:
            tool.execute(A, {**create, "webhook": "Équipe"}, Call(client=A, model="essai/m"))
        assert "Équipe" not in str(exc.value.message)
        tool.execute(A, create, Call(client=A, model="essai/m"))
    finally:
        accounts.GRANTED.reset(token)
    assert reminders.list_for(A)[0]["rights"] == ["reminder"]
    tool.execute(A, {**create, "name": "Y", "tools": ["memory"]}, Call(client=A, model="essai/m"))


# ── le déclenchement ────────────────────────────────────────────────────

def test_passage_dans_sa_conversation_sans_historique_et_vers_son_sortant(proxy, keys, monkeypatch, run_due):
    posted = []

    async def post(url, content, content_type, **kw):
        posted.append((url, json.loads(content)))
        return 200, b"ok"
    monkeypatch.setattr(net, "post", post)
    monkeypatch.setattr(slack, "ENABLED", True)
    out = webhooks.create_out(A, {"name": "Équipe", "url": "https://chat.example/h", "tool": True})
    r = new(name="Veille", cron="0 8 * * *", reply=out["id"])
    proxy.replies = [answer("Rien de neuf."), answer("Toujours rien."), answer("Encore."),
                     answer("Toujours.")]
    run_due(r["next"])
    sent = proxy.sent[-1]["messages"]
    assert len(sent) == 1 and sent[0]["role"] == "user"
    assert "not typed by the user" in sent[0]["content"] and sent[0]["content"].endswith("Résume l'actualité.")
    cid = reminders.get(A, r["id"])["conversation"]
    q, a = conversations.get(A, cid)["messages"]
    assert q["reminder"]["name"] == "Veille" and q["content"] == "Résume l'actualité."
    assert a["content"] == "Rien de neuf." and "serverTurn" not in a
    assert posted == [("https://chat.example/h", {"text": "Rien de neuf."})]
    run_due(r["next"] + 86400)
    assert len(proxy.sent[-1]["messages"]) == 1, "le passage suivant non plus n'a pas l'historique"
    assert len(conversations.get(A, cid)["messages"]) == 4
    got = reminders.get(A, r["id"])
    assert (got["runs"], got["last_error"]) == (2, "")
    webhooks.update_out(A, out["id"], {"name": "Équipe", "tool": False})
    run_due(r["next"] + 2 * 86400)
    assert len(posted) == 2, "un sortant retiré de l'outil ne reçoit plus rien"
    assert "réponse non envoyée" in reminders.get(A, r["id"])["last_error"]
    webhooks.update_out(A, out["id"], {"name": "Équipe", "tool": True})
    monkeypatch.setattr(slack, "ENABLED", False)          # l'outil `webhook` éteint depuis
    run_due(r["next"] + 3 * 86400)
    assert len(posted) == 2 and "réponse non envoyée" in reminders.get(A, r["id"])["last_error"]


def test_passage_reverifie_le_compte_et_ne_depense_rien_sinon(proxy, keys, monkeypatch, run_due):
    r = new(name="Veille", cron="0 8 * * *")
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-b"])          # la clé de A retirée
    run_due(r["next"])
    assert proxy.sent == []
    assert reminders.get(A, r["id"])["last_error"] == "compte bloqué ou clé retirée"


def test_occurrence_manquee_ou_ponctuel_en_echec_restent_notes(proxy, keys, run_due):
    hourly = new(name="Chaque heure", cron="0 * * * *")
    run_due(hourly["next"] + 3 * 3600)                     # au-delà de grace_minutes
    got = reminders.get(A, hourly["id"])
    assert proxy.sent == [] and (got["runs"], got["failures"]) == (0, 1)
    assert "manquée" in got["last_error"]
    once = new(name="Une fois", delay=600)
    proxy.replies = [(502, "upstream_error", "backend en panne")]
    run_due(once["next"])
    got = reminders.get(A, once["id"])
    assert got is not None and got["next"] is None and "panne" in got["last_error"]


def test_un_seul_passage_a_la_fois_par_rappel(proxy, keys, monkeypatch, run_due):
    r = new(name="Veille", cron="0 * * * *")
    send = relaying.send_upstream
    overlapped = []

    async def slow(call, request, path, body):
        if not overlapped:              # l'occurrence suivante arrive pendant ce tour
            monkeypatch.setattr(reminder_turn, "now", lambda: r["next"] + 3600)
            overlapped.extend(await asyncio.gather(*await reminder_turn.tick()))
        return await send(call, request, path, body)
    monkeypatch.setattr(relaying, "send_upstream", slow)
    proxy.replies = [answer("un"), answer("deux")]
    run_due(r["next"])
    assert len(proxy.sent) == 1
    assert reminders.get(A, r["id"])["failures"] == 0, "la réponse du premier passage l'emporte"
    assert reminders.get(A, r["id"])["runs"] == 1


def test_fuseau_disparu_ne_casse_ni_la_liste_ni_la_page(proxy, keys, monkeypatch, run_due):
    r = new(name="Veille", cron="0 8 * * *")
    real = cron.zone

    def gone(name):
        if name == "Europe/Paris":
            raise cron.CronError("unknown time zone")
        return real(name)
    monkeypatch.setattr(cron, "zone", gone)
    assert "UTC" in use({"command": "list"}).text
    with pytest.raises(reminders.ReminderError) as exc:
        reminders.pause(A, r["id"], False, now=T0)
    assert exc.value.status == 409
    run_due(r["next"])
    got = reminders.get(A, r["id"])
    assert proxy.sent == [] and got["next"] is None and "time zone" in got["last_error"]


def test_plafond_de_passages_par_jour(proxy, keys, monkeypatch, run_due):
    monkeypatch.setattr(reminder_turn, "MAX_PER_DAY", 1)
    r = new(name="Veille", cron="0 * * * *")
    proxy.replies = [answer("un")]
    run_due(r["next"])
    run_due(r["next"] + 3600)
    assert len(proxy.sent) == 1
    assert "plafond" in reminders.get(A, r["id"])["last_error"]


@pytest.fixture
def at_backend(proxy, monkeypatch):
    """Ce que voit le backend à chaque appel : les droits d'outils du tour
    (GRANTED), et ce que répond l'outil `reminder` qu'on y appellerait."""
    seen = []
    send = relaying.send_upstream

    async def spy(call, request, path, body):
        try:
            tool.execute(A, {"command": "create", "name": "Encore", "prompt": "p",
                             "delay_minutes": 5}, Call(client=A, model="essai/m"))
            created = True
        except ToolError:
            created = False
        seen.append((accounts.GRANTED.get(), created))
        return await send(call, request, path, body)
    monkeypatch.setattr(relaying, "send_upstream", spy)
    return seen


def test_passage_aux_droits_figes_croises(proxy, keys, at_backend, monkeypatch, run_due):
    """Les droits figés à la création, croisés avec ceux d'une clé gérée
    aujourd'hui ; une clé du TOML rattachée au compte suit son compte."""
    monkeypatch.setattr(accounts, "user", lambda uid: {"id": uid, "role": "user", "models": None})
    monkeypatch.setattr(webhook_turn, "account_owner", lambda uid: "compte-7")
    keys_now = {"k1": {"tools": frozenset({"web_search", "memory"})}}
    monkeypatch.setattr(accounts, "resolve", lambda d: keys_now.get(d))
    proxy.replies = [answer("ok"), answer("ok")]
    for name, extra in [("Gérée", {"rights": ["web_search", "webhook"], "api_key_id": "k1"}),
                        ("Révoquée", {"api_key_id": "k2"}),
                        ("TOML rattachée", {"api_key_id": A})]:
        r = new("compte-7", name=name, delay=600, account=7, **extra)
        run_due(r["next"])
    assert [g for g, _ in at_backend] == [frozenset({"web_search"}), None]
    [revoked] = reminders.list_for("compte-7")
    assert revoked["name"] == "Révoquée" and revoked["last_error"] == "clé révoquée"


def test_un_tour_sans_navigateur_ne_programme_pas_de_rappel(proxy, keys, at_backend, run_due):
    """Ni un rappel, ni un message reçu par un webhook entrant (un tiers)."""
    proxy.replies = [answer("ok"), answer("ok")]
    run_due(new(name="Veille", delay=600)["next"])
    hook, _ = webhooks.create_in(A, {"name": "Entrant", "target": "new", "model": "essai/m",
                                     "tools": ["reminder"]}, None, A)
    go(webhook_turn.handle(A, hook, "Programme un rappel.", {}))
    assert [created for _, created in at_backend] == [False, False]
    assert reminders.list_for(A) == []


def test_passage_n_herite_ni_outils_ni_prompt_de_sa_conversation(proxy, keys, monkeypatch, run_due):
    hosted_chat(monkeypatch)
    r = new(name="Veille", cron="0 8 * * *")
    proxy.replies = [answer("un"), answer("deux")]
    run_due(r["next"])
    cid = reminders.get(A, r["id"])["conversation"]
    doc = conversations.get(A, cid)
    conversations.save(A, cid, {**doc, "tools": ["web_search"], "system": "Sois bref."})
    run_due(r["next"] + 86400)
    sent = proxy.sent[-1]
    assert "tools" not in sent and [m["role"] for m in sent["messages"]] == ["user"]


def test_passage_refuse_si_le_proxy_est_devenu_ouvert(proxy, keys, monkeypatch, run_due):
    r = new(name="Veille", cron="0 8 * * *")
    monkeypatch.setattr(auth, "PROXY_API_KEYS", [])
    run_due(r["next"])
    assert proxy.sent == [] and "proxy ouvert" in reminders.get(A, r["id"])["last_error"]


def test_droits_mcp_croises_par_serveur():
    for a, b, expected in [({"mcp"}, {"mcp:srv1", "reminder"}, {"mcp:srv1"}),
                           ({"mcp:srv1", "web_search"}, {"mcp"}, {"mcp:srv1"}),
                           ({"mcp:srv1"}, {"mcp:srv2"}, set()),
                           ({"web_search", "memory"}, {"web_search"}, {"web_search"})]:
        assert reminder_turn.meet(frozenset(a), frozenset(b)) == expected, (a, b)


# ── l'historique d'une conversation (chat_history) ──────────────────────

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def test_historique_identique_a_celui_de_la_page():
    """Les cas partagés avec api.js (tests/chat_history_cases.json) : les
    mêmes messages, à l'octet près."""
    cases = json.loads((Path(__file__).parent / "chat_history_cases.json").read_text())["cases"]
    for c in cases:
        assert chat_history.messages(A, c["conv"], c["upto"]) == c["expected"], c["name"]


def test_historique_aplatit_les_outils_de_la_page_et_lit_les_images_du_compte():
    mine = conversations.add_asset(A, "c" * 16, "a.png", PNG)["url"]
    theirs = conversations.add_asset(B, "d" * 16, "b.png", PNG)["url"]
    doc = {"messages": [
        {"role": "user", "content": "regarde", "attachments": [
            {"kind": "image", "data": mine}, {"kind": "image", "data": theirs},
            {"kind": "image", "data": "https://ailleurs.example/x.png"}]},
        {"role": "assistant", "content": "", "final": "Fini.", "steps": [
            {"content": "Je lance.", "calls": [
                {"id": "c1", "name": "run_shell", "arguments": '{"cmd": "ls"}',
                 "result": "x" * 5000, "image": "data:image/png;base64,AA"}]}]}]}
    user, answer = chat_history.messages(A, doc, 2)
    urls = [p["image_url"]["url"] for p in user["content"] if p["type"] == "image_url"]
    assert len(urls) == 1 and urls[0].startswith("data:image/png;base64,"), \
        "ni l'image d'un autre compte, ni une adresse du document"
    assert answer["role"] == "assistant" and "tool_calls" not in answer
    assert answer["content"].startswith("Je lance.") and answer["content"].endswith("Fini.")
    assert "run_shell" in answer["content"] and "x" * chat_history.MAX_CALL_CHARS in answer["content"]
    assert "x" * (chat_history.MAX_CALL_CHARS + 1) not in answer["content"]
    [user, _] = chat_history.messages(A, doc, 2, images=False)
    assert user["content"] == "regarde", "un modèle sans vision ne reçoit pas les images"


# ── la conversation d'origine ───────────────────────────────────────────

ORIGIN = "o" * 16


def save_conv(owner, cid, messages, **extra):
    conversations.save(owner, cid, {"id": cid, "title": "Origine", "model": "essai/m",
                                     "system": "Sois bref.", "tools": [], "messages": messages,
                                     "updated": 1, **extra})


def from_page(args, conversation=ORIGIN, client=None):
    """L'outil appelé pendant un tour du chat de la page sur `conversation`."""
    def call():
        CONVERSATION.set(conversation)
        return use(args, client=client)
    return contextvars.copy_context().run(call)


def test_l_en_tete_de_la_page_dit_la_conversation_sauf_en_incognito():
    """…et il ne part jamais au backend."""
    def request(headers):
        return Request({"type": "http", "headers": [
            (k.encode(), v.encode()) for k, v in headers.items()]})

    def seen(headers):
        def run():
            page_chat.incognito(request(headers))
            return CONVERSATION.get()
        return contextvars.copy_context().run(run)
    assert seen({"x-conversation": ORIGIN}) == ORIGIN
    assert seen({"x-conversation": ORIGIN, "x-incognito": "1"}) == ""
    assert seen({"x-conversation": "../pas un id"}) == ""
    relayed = relaying.clean_headers(request({"x-conversation": ORIGIN, "x-equipe": "a"}),
                                     Backend("essai", {"url": "http://backend.invalid"}))
    assert "x-conversation" not in relayed and relayed.get("x-equipe") == "a"


def test_passage_dans_la_conversation_d_origine_avec_son_historique(proxy, keys, monkeypatch, run_due):
    hosted_chat(monkeypatch)
    save_conv(A, ORIGIN, [{"role": "user", "content": "Parlons de X."},
                          {"role": "assistant", "content": "X est…"}], tools=["web_search", "reminder"])
    from_page({"command": "create", "name": "Suite", "prompt": "Continue sur X.", "cron": "0 8 * * *"})
    [r] = reminders.list_for(A)
    assert (r["origin"], r["tools"]) == (ORIGIN, None)
    proxy.replies = [answer("Suite de X."), answer("Encore X.")]
    run_due(r["next"])
    sent = proxy.sent[-1]
    assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "user"]
    assert sent["messages"][1]["content"] == "Parlons de X."
    assert "not typed by the user" in sent["messages"][3]["content"]
    names = {t["function"]["name"] for t in sent["tools"]}
    assert "web_search" in names and "reminder" not in names, "ceux de la conversation, sans reminder"
    msgs = conversations.get(A, ORIGIN)["messages"]
    assert [m["content"] for m in msgs[2:]] == ["Continue sur X.", "Suite de X."]
    assert msgs[2]["reminder"]["name"] == "Suite" and msgs[2]["reminder"]["when"]
    assert reminders.get(A, r["id"])["conversation"] == "", "pas de conversation dédiée"
    # Le passage suivant rejoue le premier tel que le modèle l'a reçu.
    run_due(r["next"] + 86400)
    again = proxy.sent[-1]["messages"]
    assert again[:4] == sent["messages"] and again[4] == {"role": "assistant", "content": "Suite de X."}


def test_nouvelle_conversation_si_demandee_ou_si_l_origine_n_est_plus(proxy, keys, run_due):
    save_conv(A, ORIGIN, [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}])
    save_conv(B, "b" * 16, [{"role": "user", "content": "secret de B"}])
    from_page({"command": "create", "name": "Nouvelle", "prompt": "p", "delay_minutes": 5,
               "conversation": "new"})
    from_page({"command": "create", "name": "Supprimée", "prompt": "p", "delay_minutes": 6})
    from_page({"command": "create", "name": "Chez B", "prompt": "p", "delay_minutes": 7},
              conversation="b" * 16)
    conversations.delete(A, ORIGIN)
    proxy.replies = [answer("1"), answer("2"), answer("3")]
    for r in reminders.list_for(A):
        run_due(r["next"])
    for sent in proxy.sent:
        assert [m["role"] for m in sent["messages"]] == ["user"], "la consigne seule"
    assert conversations.get(A, ORIGIN) is None, "l'origine supprimée n'est pas recréée"
    assert [m["content"] for m in conversations.get(B, "b" * 16)["messages"]] == ["secret de B"]


def test_outils_vides_donnes_ne_suivent_pas_ceux_de_la_conversation(proxy, keys, monkeypatch,
                                                                   run_due):
    hosted_chat(monkeypatch)
    save_conv(A, ORIGIN, [{"role": "user", "content": "x"}], tools=["web_search"])
    from_page({"command": "create", "name": "Sans", "prompt": "p", "delay_minutes": 5,
               "tools": []})
    [r] = reminders.list_for(A)
    proxy.replies = [answer("ok")]
    run_due(r["next"])
    assert "tools" not in proxy.sent[-1] and len(proxy.sent[-1]["messages"]) == 3


def test_deux_rappels_dans_la_meme_conversation_passent_l_un_apres_l_autre(proxy, keys,
                                                                          run_due):
    save_conv(A, ORIGIN, [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}])
    for name in ("Un", "Deux"):
        from_page({"command": "create", "name": name, "prompt": name, "at": "2026-12-25T08:00"})
    proxy.replies = [answer("r1"), answer("r2")]
    run_due(reminders.list_for(A)[0]["next"])
    first, second = proxy.sent
    assert second["messages"][len(first["messages"])] == {"role": "assistant", "content": "r1"}, \
        "le second voit la réponse du premier"
    roles = [m["role"] for m in conversations.get(A, ORIGIN)["messages"]]
    assert roles == ["user", "assistant"] * 3


def test_origine_supprimee_au_dernier_moment_n_est_pas_recreee(proxy, keys, monkeypatch, run_due):
    """Supprimée entre le choix et l'écriture (pendant l'attente) : le
    passage a lieu dans la conversation dédiée, l'origine reste supprimée."""
    monkeypatch.setattr(webhook_turn, "chat_tool_groups",
                        lambda: [{"type": "web_search"}, {"type": "reminder"}])
    hosted_chat(monkeypatch)
    assert webhook_turn.declarable(["web_search", "reminder"]) == ["web_search"], \
        "un tour du proxy ne déclare jamais reminder"
    save_conv(A, ORIGIN, [{"role": "user", "content": "x"}])
    from_page({"command": "create", "name": "Suite", "prompt": "p", "delay_minutes": 5})
    [r] = reminders.list_for(A)
    real = webhook_turn._quiet

    async def deleted_meanwhile(owner, cid):
        await asyncio.to_thread(conversations.delete, owner, cid)
        await real(owner, cid)
    monkeypatch.setattr(webhook_turn, "_quiet", deleted_meanwhile)
    proxy.replies = [answer("ok")]
    run_due(r["next"])
    assert conversations.get(A, ORIGIN) is None
    assert [m["role"] for m in proxy.sent[-1]["messages"]] == ["user"]
    [dedicated] = conversations.list_all(A)
    assert [m["content"] for m in dedicated["messages"]] == ["p", "ok"]


def test_passage_attend_la_reponse_que_le_navigateur_ecrit(proxy, keys, monkeypatch, run_due):
    streaming = {"role": "assistant", "content": "en cours…", "started": int(time.time() * 1000),
                 "duration": 0}
    save_conv(A, ORIGIN, [{"role": "user", "content": "q"}, streaming])
    from_page({"command": "create", "name": "Suite", "prompt": "p", "delay_minutes": 5})
    [r] = reminders.list_for(A)
    waited = []

    async def sleep(seconds):          # le navigateur finit sa réponse pendant l'attente
        waited.append(seconds)
        doc = conversations.get(A, ORIGIN)
        doc["messages"][-1] = {**streaming, "content": "fini", "duration": 1.0}
        conversations.save(A, ORIGIN, doc, doc.pop("rev"))
    monkeypatch.setattr(webhook_turn.asyncio, "sleep", sleep)
    proxy.replies = [answer("ok")]
    run_due(r["next"])
    assert waited and [m["content"] for m in conversations.get(A, ORIGIN)["messages"]] \
        == ["q", "fini", "p", "ok"]


# ── la page ─────────────────────────────────────────────────────────────

def test_routes_de_la_page_par_compte(proxy, keys):
    c = proxy.client
    r = new(name="Veille", cron="0 8 * * *", now=time.time())       # repris maintenant
    assert c.post("/ui/login", json={"key": "sk-a"}).status_code == 200
    assert c.get("/ui/session").json()["reminders"] is True
    got = c.get("/ui/reminders")
    [shown] = got.json()["reminders"]
    assert shown["name"] == "Veille" and A not in got.text and "api_key_id" not in shown
    assert c.put(f"/ui/reminders/{r['id']}", json={"paused": True}).json()["reminder"]["next"] is None
    assert c.put(f"/ui/reminders/{r['id']}", json={"paused": False}).json()["reminder"]["next"]
    c.cookies.clear()
    assert c.post("/ui/login", json={"key": "sk-b"}).status_code == 200
    assert c.get("/ui/reminders").json()["reminders"] == []
    assert c.put(f"/ui/reminders/{r['id']}", json={"paused": True}).status_code == 404
    assert c.delete(f"/ui/reminders/{r['id']}").json()["deleted"] is False
    assert reminders.get(A, r["id"])["next"] is not None
