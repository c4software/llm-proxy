"""Les tâches longues (storage/tasks.py, tools/finish_task.py,
ui/task_turn.py, ui/task_routes.py) : le magasin cloisonné par compte, la
boucle menée par le proxy (vérification, échéance, réessais, arrêt), les
routes de la page et l'écriture bloquée pendant une tâche. Sans réseau :
le backend (relaying.send_upstream) est remplacé ; l'horloge de la boucle
(task_turn.now) et son attente (task_turn.pause) sont posées par le test."""

import asyncio
import base64
import copy
import io
import json
import os
import subprocess
import tarfile

import httpx2
import pytest

from fakes import (KEY, FakeUpstream, bearer, chat_doc, chunk, everywhere, go, hosted_chat,
                   login, stream, tool_call, usage)

from llm_proxy import prompts, tools
from llm_proxy.access import auth
from llm_proxy.core.identity import owner as digest
from llm_proxy.storage import conversations, tasks
from llm_proxy.surfaces import chat_api
from llm_proxy.tools import clock, code_execution, finish_task
from llm_proxy.tools.contract import Call, ToolError
from llm_proxy.ui import dashboard, task_routes, task_turn, webhook_turn
from llm_proxy.ui import conversation_routes
from llm_proxy.upstream import activity, relaying

T0 = 1_800_000_000.0
CID = "c" * 16
A = B = ""


@pytest.fixture(autouse=True)
def base(monkeypatch, tmp_path, secret_client):
    global A, B
    A, B = digest("sk-a"), digest("sk-b")
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))
    everywhere(monkeypatch, tasks, "ENABLED", True)
    everywhere(monkeypatch, dashboard, "UI_CHAT", True)
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-a", "sk-b", KEY])
    monkeypatch.setattr(task_turn, "now", lambda: T0)
    monkeypatch.setattr(task_turn, "pause", lambda s: asyncio.sleep(0))


@pytest.fixture
def loop(proxy, monkeypatch):
    """`proxy`, les outils hébergés du chat, avec `finish_task`, `clock` et
    `code_execution` pour de vrai, quand ils sont actifs là où l'on
    demande (Tool.enabled) ; run(task) : la tâche menée jusqu'à son issue."""
    hosted_chat(monkeypatch)
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-a", "sk-b", KEY])
    real, fake = type(proxy.hosted), proxy.hosted
    monkeypatch.setattr(tools, "Hosted", lambda **kw: real(
        tools=[*fake.tools, *(t for t in (finish_task.TOOL, clock.TOOL, code_execution.TOOL)
                              if t.enabled)],
        memory=fake.memory))

    async def main(t):
        await task_turn.start(t)
    proxy.run = lambda t: go(main(t))
    return proxy


def save_conv(owner, cid=CID, messages=None, **extra):
    conversations.save(owner, cid, {"id": cid, "title": "T", "model": "essai/m",
                                    "system": "Sois bref.", "tools": [],
                                    "messages": messages or [], "updated": 1, **extra})


def new(owner=None, minutes=30, **fields) -> dict:
    return tasks.create(owner or A, {"conversation": CID, "prompt": "Écris et teste f().",
                                     "model": "essai/m", "minutes": minutes, **fields}, T0)


def text(content):
    return chat_doc({"role": "assistant", "content": content}, "stop", 10, 3)


def finish(outcome="done", summary="f() écrite et testée.", before=""):
    return chat_doc({"role": "assistant", "content": before, "tool_calls": [
        {"id": "call_f", "type": "function", "function": {
            "name": "finish_task",
            "arguments": json.dumps({"outcome": outcome, "summary": summary})}}]},
        "tool_calls", 10, 3)


def calls(*names):
    """Une réponse qui appelle ces outils d'un coup (finish_task : « done »)."""
    args = {"finish_task": json.dumps({"outcome": "done", "summary": "Fait."})}
    return chat_doc({"role": "assistant", "content": "", "tool_calls": [
        {"id": f"call_{i}", "type": "function",
         "function": {"name": n, "arguments": args.get(n, "{}")}}
        for i, n in enumerate(names)]}, "tool_calls", 10, 3)


def replies(*bodies):
    return [b if isinstance(b, tuple) else FakeUpstream(b) for b in bodies]


# ── le magasin ──────────────────────────────────────────────────────────

def test_bornes_d_une_tache():
    """Une tâche en cours par conversation (409), par compte au plus
    [tasks].max_running_per_account (429) ; une durée hors bornes, une
    consigne vide : refusées."""
    new()
    for fields, status in (({}, 409), ({"conversation": "d" * 16}, 429)):
        with pytest.raises(tasks.TaskError) as exc:
            new(**fields)
        assert exc.value.status == status, fields
    for fields in ({"minutes": 0}, {"minutes": tasks.MAX_MINUTES + 1}, {"minutes": True},
                   {"prompt": " "}, {"model": ""}, {"tools": "web_search"}):
        try:
            new(B, **fields)
        except tasks.TaskError:
            continue
        pytest.fail(f"accepté : {fields}")


def test_un_autre_compte_ne_voit_ni_ne_finit_la_tache():
    t = new()
    assert tasks.get(B, t["id"]) is None and tasks.list_for(B) == []
    assert tasks.running_in(B, CID) is None
    assert not tasks.finish(B, t["id"], "stopped")
    assert tasks.get(A, t["id"])["status"] == tasks.RUNNING


def test_au_demarrage_les_taches_en_cours_sont_interrompues_a_chaque_fois():
    """Deux redémarrages de suite : une tâche lancée entre les deux est
    interrompue aussi (pas un nettoyage joué une seule fois)."""
    first = new()
    assert tasks.interrupt_running() == 1
    second = new()
    assert tasks.interrupt_running() == 1
    for t in (first, second):
        got = tasks.get(A, t["id"])
        assert (got["status"], got["error"]) == ("incomplete", tasks.INTERRUPTED)


# ── les outils ──────────────────────────────────────────────────────────

def test_finish_task_et_l_echeance_n_existent_que_dans_une_tache(monkeypatch):
    """Hors d'une tâche, ni finish_task ni l'échéance ; dans une tâche,
    finish_task note l'issue et `clock` donne l'échéance et le temps
    restant, en heures au-delà d'une heure."""
    monkeypatch.setattr(clock, "now", lambda: T0)
    call = Call()
    assert not finish_task.TOOL.enabled
    with pytest.raises(ToolError):
        go(finish_task.TOOL.run({"outcome": "done", "summary": "s"}, call))
    assert "deadline" not in go(clock.TOOL.run({}, call)).text

    async def inside():
        finish_task.CURRENT.set(current := finish_task.Current(deadline=T0 + 1800))
        assert finish_task.TOOL.enabled
        for bad in ({"outcome": "fini", "summary": "s"}, {"outcome": "done", "summary": " "}):
            with pytest.raises(ToolError):
                await finish_task.TOOL.run(bad, call)
        await finish_task.TOOL.run({"outcome": "done", "summary": " Fait. "}, call)
        return current, (await clock.TOOL.run({}, call)).text
    current, now = go(inside())
    assert (current.outcome, current.summary) == ("done", "Fait.")
    assert prompts.text("clock.deadline", deadline="2027-01-15T08:30:00Z", left="30 min") in now

    async def later(seconds):
        finish_task.CURRENT.set(finish_task.Current(deadline=T0 + seconds))
        return (await clock.TOOL.run({}, call)).text
    for seconds, left in ((3 * 3600 + 12 * 60, "3 h 12"), (58 * 60 + 30, "59 min"),
                          (59 * 60 + 1, "1 h 00"), (1, "1 min"), (0.5, "0 min"), (-5, "0 min")):
        text = go(later(seconds))
        assert f"({left} left)" in text, (seconds, text)


# ── la boucle ───────────────────────────────────────────────────────────

def test_une_tache_finie_est_verifiee_puis_close(loop):
    """Le premier tour reçoit la consigne marquée, `finish_task` et `clock` ;
    le modèle dit la tâche finie : une relance de vérification ; il la
    redit : `done`, avec son résumé. Chaque tour est rangé dans la
    conversation, la réponse entière (le texte d'avant l'outil compris)."""
    save_conv(A, messages=[{"id": "q0", "role": "user", "content": "Contexte : f() existe."},
                           {"id": "r0", "role": "assistant", "content": "Vu."}])
    t = new()
    activity.clear()
    loop.replies = replies(finish(before="Je vérifie."), text("Fini."),
                           finish(summary="Vérifiée."), text("Vraiment fini."))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["summary"], got["rounds"], got["nudges"]) == \
        ("done", "Vérifiée.", 2, 1)
    first = loop.sent[0]
    assert {d["function"]["name"] for d in first["tools"]} >= {"finish_task", "clock"}
    assert first["messages"][0] == {"role": "system", "content": "Sois bref."}
    assert first["messages"][-1]["content"] == prompts.text(
        "messages.task", round=1, left="30 min", prompt="Écris et teste f().")
    assert loop.sent[2]["messages"][-1]["content"].endswith(prompts.text("tasks.verify"))
    msgs = conversations.get(A, CID)["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] * 3
    assert msgs[2]["task"]["step"] == "start" and msgs[4]["task"]["step"] == "verify"
    assert msgs[3]["content"].startswith("Je vérifie.") and msgs[3]["content"].endswith("Fini.")
    assert not any(m.get("serverTurn") for m in msgs)
    assert {d.entry.source for d in activity.recent()} == {"task"}, "la source des tours"


def test_code_execution_reserve_aux_taches_n_est_offert_qu_a_leurs_tours(loop, monkeypatch):
    """[tools.code_execution].tasks_only : l'outil manque à l'API (liste et
    appel direct), et chaque tour de tâche le reçoit d'office, sans que la
    conversation l'ait choisi — sauf si les droits figés de la clé ne le
    permettent pas : la tâche se mène alors sans lui."""
    everywhere(monkeypatch, code_execution, "ENABLED", True)
    for only, api in ((False, True), (True, False)):
        everywhere(monkeypatch, code_execution, "TASKS_ONLY", only)
        names = {t["name"] for t in loop.client.get("/v1/tools", headers=bearer(KEY)).json()["data"]}
        assert ("code_execution" in names) is api, only
    r = loop.client.post("/v1/tools/code_execution", headers=bearer(KEY),
                         json={"language": "python", "code": "print(1)"})
    assert r.status_code == 404, r.text
    save_conv(A)
    for rights, offered in ((None, True), (["web_search"], False)):
        loop.sent.clear()
        loop.replies = replies(finish(), text("Fini."), finish(summary="Vérifiée."), text("Ok."))
        t = new(rights=rights)
        loop.run(t)
        assert tasks.get(A, t["id"])["status"] == "done", rights
        assert len(loop.sent) == 4 and all(
            ("code_execution" in {d["function"]["name"] for d in sent["tools"]}) is offered
            for sent in loop.sent), rights


def test_un_budget_d_outils_epuise_renvoie_au_tour_suivant(loop, monkeypatch):
    """Dans un tour, le plafond d'appels atteint : un appel de trop lit
    que le budget revient au tour suivant ; un budget épuisé sans refus
    retire tous les outils, finish_task compris, et le dit ; un
    finish_task qui épuise les outils n'est suivi d'aucune autre
    consigne que la sienne."""
    everywhere(monkeypatch, tools, "MAX_CALLS", 1)
    save_conv(A)
    loop.replies = replies(calls("clock", "clock"), text("Point 1."),
                           calls("clock"), text("Point 2."),
                           calls("clock", "finish_task"), text("Fini."),
                           finish(summary="Vérifiée."), text("Ok."))
    t = new()
    loop.run(t)
    assert tasks.get(A, t["id"])["status"] == "done"
    refused, spent, recorded = (loop.sent[i]["messages"][-1]["content"] for i in (1, 3, 5))
    assert refused.endswith(prompts.text("tool_loop.round_over")), refused
    assert spent.endswith(prompts.text("tool_loop.budget_spent_task")), spent
    assert recorded == prompts.text("finish_task.recorded"), recorded
    assert all("tools" not in loop.sent[i] for i in (1, 3, 5))


def test_l_avancement_d_un_tour_est_range_pendant_le_tour(loop, monkeypatch):
    """Pendant un tour, la réponse « en cours » reçoit au fil du flux le
    texte déjà écrit et les appels d'outils hébergés (en cours, puis
    finis), à la forme de ceux de la page ; la réponse rangée à la fin les
    garde, avec la coupure du texte avant l'outil (en unités UTF-16, comme
    la page) et l'usage du tour."""
    monkeypatch.setattr(webhook_turn, "PROGRESS_SECONDS", 0)
    seen, real = [], conversations.save

    def spy(owner, cid, doc, *rest, **kw):
        last = (doc.get("messages") or [{}])[-1]
        if last.get("serverTurn"):
            seen.append(copy.deepcopy(last))
        return real(owner, cid, doc, *rest, **kw)
    monkeypatch.setattr(conversations, "save", spy)
    save_conv(A)
    loop.replies = replies(
        stream(chunk({"content": "Je regarde l'heure 🕐."}), tool_call(0, "call_c", "clock", "{}"),
               chunk(finish="tool_calls")),
        stream(chunk({"content": "Il est tard."}), chunk(finish="stop"), usage(40, 5)),
        finish(), text("Fini."), finish(summary="Vérifiée."), text("Ok."))
    t = new()
    loop.run(t)
    assert tasks.get(A, t["id"])["status"] == "done"
    shown = [(m["content"], [(c["name"], c["status"]) for c in m.get("tools") or []])
             for m in seen]
    assert ("Je regarde l'heure 🕐.", [("clock", "running")]) in shown, shown
    assert ("Je regarde l'heure 🕐.", [("clock", "done")]) in shown, shown
    first = conversations.get(A, CID)["messages"][1]
    assert first["content"].startswith("Je regarde l'heure 🕐.") \
        and first["content"].endswith("Il est tard.")
    assert [(c["name"], c["status"]) for c in first["tools"]] == [("clock", "done")]
    assert first["cuts"] == [{"reasoningEnd": 0, "contentEnd": len("Je regarde l'heure .") + 2,
                              "toolsEnd": 1}], "🕐 : deux unités UTF-16"
    assert first["usage"]["completion_tokens"] == 5
    assert not first.get("serverTurn")


def test_les_outils_des_tours_anciens_sont_rejoues_condenses(loop, monkeypatch):
    """[tasks].full_rounds : les derniers échanges d'outils sont rejoués
    entiers, les plus anciens condensés — le début des résultats et des
    longs arguments, en JSON valide ; la mémoire du proxy, elle, les garde
    entiers (une tâche suivante, plus large, les relit entiers) ; hors
    tâche, rien n'est condensé."""
    monkeypatch.setattr(tasks, "FULL_ROUNDS", 1)
    monkeypatch.setattr(webhook_turn, "chat_tool_groups", lambda: [{"type": "web_search"}])
    loop.hosted.result = tools.Result("R" * 3000)
    page = json.dumps({"url": "https://exemple.fr/" + "p" * 2000})

    def fetch(n):
        return chat_doc({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"call_{n}", "type": "function",
             "function": {"name": "web_fetch", "arguments": page}}]}, "tool_calls", 10, 3)
    save_conv(A, tools=["web_search"])
    loop.replies = replies(fetch(1), text("Tour 1."), fetch(2), text("Tour 2."),
                           finish(), text("Fini."), finish(summary="Vérifiée."), text("Ok."))
    t = new()
    loop.run(t)
    assert tasks.get(A, t["id"])["status"] == "done"

    def replayed(sent):
        results = [m["content"] for m in sent["messages"] if m["role"] == "tool"]
        args = [json.loads(tc["function"]["arguments"])["url"]
                for m in sent["messages"] for tc in m.get("tool_calls") or []
                if tc["function"]["name"] == "web_fetch"]
        return results, args
    results, args = replayed(loop.sent[4])          # tour 3 : le tour 1 condensé, le 2 entier
    assert len(results) == 2 and results[1] == "R" * 3000, [len(r) for r in results]
    assert results[0] == "R" * 500 + prompts.text("tool_loop.condensed", chars=2500)
    assert len(args[0]) < 700 and args[1] == json.loads(page)["url"]
    results, _ = replayed(loop.sent[2])             # tour 2 : le tour 1 entier
    assert results == ["R" * 3000]

    # La même conversation, par une requête ordinaire (pas un tour de
    # tâche) : les deux échanges reviennent entiers.
    seen = [m for m in loop.sent[4]["messages"] if m["role"] != "tool" and not m.get("tool_calls")]
    loop.sent.clear()
    loop.replies = replies(text("Ok."))
    r = loop.client.post("/v1/chat/completions", headers=bearer("sk-a"), json={
        "model": "essai/m", "messages": seen, "tools": [{"type": "web_search"}]})
    assert r.status_code == 200, r.text
    results, _ = replayed(loop.sent[0])
    assert results == ["R" * 3000] * 2, [len(r) for r in results]

    monkeypatch.setattr(tasks, "FULL_ROUNDS", 10)
    loop.sent.clear()
    loop.replies = replies(finish(), text("Fini."), finish(summary="Vérifiée."), text("Ok."))
    loop.run(new())
    results, _ = replayed(loop.sent[0])
    assert results[:2] == ["R" * 3000] * 2, [len(r) for r in results]


def test_echeance_et_plafond_de_tours_clos_la_tache_incomplete(loop, monkeypatch):
    """Échéance passée après un tour, ou pendant l'attente de son créneau
    (le tour n'est alors pas mené) ; [tasks].max_rounds tours atteints."""
    save_conv(A)
    t = new()
    monkeypatch.setattr(task_turn, "now", lambda: T0 + 3600 if loop.sent else T0)
    loop.replies = replies(text("Je commence."))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["rounds"]) == ("incomplete", 1) and "échéance" in got["error"]

    save_conv(A, "w" * 16)
    t = new(conversation="w" * 16)
    sent = len(loop.sent)
    clock_ = iter([T0])                       # le contrôle de la boucle, puis l'attente finie
    monkeypatch.setattr(task_turn, "now", lambda: next(clock_, T0 + 3600))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["rounds"]) == ("incomplete", 0) and len(loop.sent) == sent
    assert conversations.get(A, "w" * 16)["messages"] == [], "aucun tour rangé"

    monkeypatch.setattr(task_turn, "now", lambda: T0)
    monkeypatch.setattr(task_turn, "MAX_ROUNDS", 2)
    save_conv(A, "d" * 16)
    t = new(conversation="d" * 16)
    loop.replies = replies(text("Un."), text("Deux."))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["rounds"]) == ("incomplete", 2) and "max_rounds" in got["error"]


def test_une_erreur_passagere_est_reessayee_une_autre_clot_la_tache(loop, monkeypatch):
    """Passagère : le même tour redonné (une vérification reste une
    vérification), [tasks].retries fois au plus ; définitive, ou contexte
    plein : la tâche se clôt."""
    save_conv(A)
    t = new()
    loop.replies = replies((503, "server_error", "surchargé"), finish(), text("ok"),
                           (503, "server_error", "surchargé"), finish(), text("ok"))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["nudges"]) == ("done", 1)
    roles = [m["role"] for m in conversations.get(A, CID)["messages"]]
    assert roles == ["user", "assistant"] * 2, "les tours en erreur sont retirés"
    for sent in loop.sent:
        users = [m["role"] for m in sent["messages"]]
        assert ("user", "user") not in zip(users, users[1:]), "pas deux questions de suite"
    assert loop.sent[-2]["messages"][-1]["content"].endswith(prompts.text("tasks.verify")), \
        "la vérification en erreur est redonnée"

    monkeypatch.setattr(task_turn, "RETRIES", 2)
    save_conv(A, "f" * 16)
    t = new(conversation="f" * 16)
    loop.replies = replies(*[(503, "server_error", "surchargé")] * 3)
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["rounds"]) == ("failed", 3)

    save_conv(A, "d" * 16)
    t = new(conversation="d" * 16)
    loop.replies = replies((400, "invalid_request_error", "modèle refusé"))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["rounds"]) == ("failed", 1) and "modèle refusé" in got["error"]

    save_conv(A, "e" * 16)
    t = new(conversation="e" * 16)
    loop.replies = replies((400, "invalid_request_error",
                            "This model's maximum context length is 8192 tokens"))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["error"]) == ("incomplete", "contexte du modèle plein")


def test_une_tache_bloquee_se_clot_avec_son_resume(loop):
    save_conv(A)
    t = new()
    loop.replies = replies(finish("blocked", "Il me faut l'accès au dépôt."), text("Bloqué."))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["summary"]) == ("incomplete", "Il me faut l'accès au dépôt.")


def test_une_cle_retiree_en_cours_de_tache_la_fait_echouer(loop, monkeypatch):
    save_conv(A)
    t = new()
    inner = relaying.send_upstream

    async def once_then_revoke(*args):
        monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-b"])
        return await inner(*args)
    monkeypatch.setattr(relaying, "send_upstream", once_then_revoke)
    loop.replies = replies(text("Je commence."))
    loop.run(t)
    got = tasks.get(A, t["id"])
    assert (got["status"], got["rounds"]) == ("failed", 1) and "clé retirée" in got["error"]


def test_arreter_une_tache_annule_son_tour_et_range_la_reponse(loop, monkeypatch):
    """Arrêtée pendant que le modèle répond : le tour est annulé, sa
    réponse « en cours » rangée en erreur ; la tâche reste `stopped`."""
    save_conv(A)
    t = new()

    async def scenario():
        entered = asyncio.Event()

        async def hang(*args):
            entered.set()
            await asyncio.sleep(3600)
        monkeypatch.setattr(relaying, "send_upstream", hang)
        running = task_turn.start(t)
        # Le modèle appelé, ou la tâche finie sans lui (le test échoue alors).
        await asyncio.wait({running, asyncio.ensure_future(entered.wait())},
                           return_when=asyncio.FIRST_COMPLETED)
        assert entered.is_set(), tasks.get(A, t["id"])
        assert await task_turn.stop(A, t["id"], "stopped", "arrêtée par l'utilisateur")
        assert running.done()
    go(scenario())
    got = tasks.get(A, t["id"])
    assert (got["status"], got["error"]) == ("stopped", "arrêtée par l'utilisateur")
    last = conversations.get(A, CID)["messages"][-1]
    assert last["error"] == webhook_turn.STOPPED and not last.get("serverTurn")


# ── le dossier de travail ───────────────────────────────────────────────

class Executor:
    """L'exécuteur doublé à la frontière de code_execution (execute,
    sessions, status, destroy) : un bac par (client, session) est un
    dossier sous `root`, où le VRAI programme tourne (bash, /work remplacé
    par ce dossier) ; l'archive du dossier de travail y est rendue comme
    un fichier produit. `age` (s) : de quoi vieillir un bac."""

    def __init__(self, root):
        self.root, self.bacs, self.calls, self.destroyed = root, {}, [], []
        self.limits = {"lifetime": 6 * 3600, "timeout": 120}
        self.packing = None         # un asyncio.Event : la réponse d'un archivage l'attend
        self.packed = asyncio.Event()   # posé quand une archive est faite
        self.broken = False         # l'archivage répond 500
        (root / "tmp").mkdir(parents=True)

    def seed(self, client, session, *names):
        """Un bac existant de (client, session), avec ces fichiers."""
        work = self.root / f"seed{len(self.bacs)}"
        work.mkdir()
        for name in names:
            (work / name).write_text("1")
        self.bacs[(client, session)] = {"dir": work, "age": 0}
        return self.bacs[(client, session)]

    def files(self, client, session) -> set[str]:
        """Les fichiers du bac, hors l'archive que l'issue d'une tâche y laisse."""
        bac = self.bacs[(client, session)]["dir"]
        return {str(f.relative_to(bac)) for f in bac.rglob("*")
                if f.is_file() and f.name != code_execution.WORKSPACE}

    async def execute(self, body, timeout, transport=None):
        packing = code_execution.WORKSPACE in body["code"] and "tar czf" in body["code"]
        if packing and self.broken:
            return httpx2.Response(500, json={"error": {"message": "panne"}})
        key = (body["client"], body["session"])
        fresh = key not in self.bacs
        if fresh:
            work = self.root / f"bac{len(self.calls)}"
            work.mkdir()
            self.bacs[key] = {"dir": work, "age": 0}
        work = self.bacs[key]["dir"]
        self.calls.append({"client": key[0], "session": key[1], "code": body["code"],
                           "fresh": fresh})
        for f in body.get("inputs", ()):
            (work / f["name"]).write_bytes(base64.b64decode(f["data"]))
        code = body["code"].replace("cd /work", f"cd {work}")
        done = subprocess.run(["bash", "-c", f"cd {work}\n{code}"], capture_output=True,
                              env={**os.environ, "TMPDIR": str(self.root / "tmp")})
        archive = work / code_execution.WORKSPACE
        produced = [{"name": archive.name, "data": base64.b64encode(
            archive.read_bytes()).decode()}] if archive.is_file() else []
        if packing and self.packing is not None:      # l'archive faite, la réponse en route
            self.packed.set()
            await self.packing.wait()
        return httpx2.Response(200, json={"exit_code": done.returncode, "fresh": fresh,
                                          "output": done.stdout.decode(), "files": produced})

    async def sessions(self, client=None, transport=None):
        return [{"session": s, "age": bac["age"]} for (c, s), bac in self.bacs.items()
                if client is None or c == client]

    async def status(self, transport=None):
        return {"limits": self.limits}

    async def destroy(self, client, session, transport=None):
        self.destroyed.append((client, session))
        return self.bacs.pop((client, session), None) is not None

    async def peek(self, client, session, transport=None):
        """Les fichiers du bac, tels que l'exécuteur les lit ; None : en panne."""
        if self.broken:
            return None
        bac = self.bacs.get((client, session))
        if bac is None:
            return {"open": False, "files": [], "skipped": []}
        return {"open": True, "skipped": [], "files": [
            {"name": str(f.relative_to(bac["dir"])), "data": f.read_bytes()}
            for f in sorted(bac["dir"].rglob("*")) if f.is_file()]}


@pytest.fixture
def executor(monkeypatch, tmp_path):
    """code_execution réservé aux tâches, configuré, sur l'exécuteur doublé."""
    fake = Executor(tmp_path / "executor")
    everywhere(monkeypatch, code_execution, "ENABLED", True)
    everywhere(monkeypatch, code_execution, "TASKS_ONLY", True)
    monkeypatch.setattr(code_execution, "URL", "http://executor.test")
    monkeypatch.setattr(code_execution, "TOKEN", "jeton")
    for name in ("execute", "sessions", "status", "destroy", "peek"):
        monkeypatch.setattr(code_execution, name, getattr(fake, name))
    return fake


def run_code(code):
    return chat_doc({"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_x", "type": "function", "function": {
            "name": "code_execution", "arguments": json.dumps({"language": "bash", "code": code})}}]},
        "tool_calls", 10, 3)


def done_after(*first):
    return replies(*first, finish(), text("Fini."), finish(summary="Vérifiée."), text("Ok."))


def names(archive: bytes) -> set[str]:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        return {m.name for m in tar if m.isfile()}


def test_une_tache_relancee_reprend_le_bac_de_sa_conversation(loop, executor):
    """Le bac d'une tâche est celui de sa conversation, pas celui que la
    mémoire des échanges retrouve : une seconde tâche dans la même
    conversation reprend ses fichiers ; une autre conversation a le sien."""
    other = "d" * 16
    save_conv(A)
    save_conv(A, other)
    for cid in (CID, CID, other):
        loop.replies = done_after(run_code("touch f"), text("Fait."))
        t = new(conversation=cid)
        loop.run(t)
        assert tasks.get(A, t["id"])["status"] == "done", cid
    ran = [(c["client"], c["session"], c["fresh"]) for c in executor.calls if c["code"] == "touch f"]
    assert ran == [(A, code_execution.session_of(CID), True),
                   (A, code_execution.session_of(CID), False),
                   (A, code_execution.session_of(other), True)], ran


def test_a_l_issue_le_dossier_de_travail_est_archive(loop, executor, monkeypatch):
    """À l'issue d'une tâche, /work est archivé avec la conversation, sans
    les caches ; un bac resté vide, ou un exécuteur injoignable, ne laisse
    pas d'archive et n'empêche pas la tâche."""
    save_conv(A)
    loop.replies = done_after()
    loop.run(new())
    assert tasks.workspace(A, CID) is None
    loop.replies = done_after(run_code("mkdir -p __pycache__ && touch __pycache__/x.pyc rapport.md"),
                              text("Fait."))
    loop.run(new())
    assert names(tasks.workspace(A, CID)) == {"rapport.md"}
    assert tasks.workspace(B, CID) is None
    executor.bacs.clear()
    tasks.drop_workspace(A, CID)

    async def down(*args, **kwargs):
        return None
    for name in ("sessions", "status"):
        monkeypatch.setattr(code_execution, name, down)
    loop.replies = done_after()
    t = new()
    loop.run(t)
    assert tasks.get(A, t["id"])["status"] == "done" and tasks.workspace(A, CID) is None


def test_un_bac_absent_ou_trop_vieux_recoit_la_derniere_archive(loop, executor):
    """Avant le premier tour : sans bac, la dernière archive de la
    conversation est dépliée dans un bac neuf ; un bac qui ne vivrait pas
    jusqu'à l'échéance est archivé, détruit, puis remplacé de même."""
    session = code_execution.session_of(CID)
    save_conv(A)
    old = executor.root / "ancien"
    old.mkdir()
    (old / "ancien.py").write_text("1")
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        tar.add(old / "ancien.py", "ancien.py")
    tasks.keep_workspace(A, CID, archive.getvalue())
    loop.replies = done_after()
    loop.run(new())
    assert executor.files(A, session) == {"ancien.py"}
    first = executor.bacs[(A, session)]
    (first["dir"] / "neuf.py").write_text("1")
    first["age"] = 6 * 3600 - 120 - 60          # une minute de vie, la tâche en veut 35
    executor.broken = True                       # pas d'archive : le bac reste
    loop.replies = done_after()
    loop.run(new())
    assert executor.destroyed == [] and executor.bacs[(A, session)] is first
    executor.broken = False
    loop.replies = done_after()
    loop.run(new())
    assert executor.destroyed == [(A, session)]
    assert executor.bacs[(A, session)]["dir"] != first["dir"]
    assert executor.files(A, session) == {"ancien.py", "neuf.py"}


def test_une_tache_arretee_garde_son_dossier_sauf_conversation_supprimee(
        loop, executor, monkeypatch):
    """Arrêtée, une tâche garde l'archive de son dossier de travail, prête
    quand l'arrêt répond ; la conversation supprimée pendant un archivage,
    celui-ci est annulé et rien ne reste."""
    save_conv(A)
    executor.seed(A, code_execution.session_of(CID), "rapport.md")

    async def hang(*args):
        await asyncio.sleep(3600)
    monkeypatch.setattr(relaying, "send_upstream", hang)

    async def stopped(t):
        running = task_turn.start(t)
        await asyncio.sleep(0)
        assert await task_turn.stop(A, t["id"], "stopped", "arrêtée par l'utilisateur")
        assert running.done()
    go(stopped(new()))
    assert names(tasks.workspace(A, CID)) == {"rapport.md"}

    tasks.drop_workspace(A, CID)
    monkeypatch.setattr(task_turn, "STOP_WAIT", 0)

    async def forgotten(t):
        executor.packing, executor.packed = asyncio.Event(), asyncio.Event()
        running = task_turn.start(t)
        await asyncio.sleep(0)
        assert await task_turn.stop(A, t["id"], "stopped", "arrêtée par l'utilisateur")
        assert running.done()
        await executor.packed.wait()         # l'archive faite, pas encore rangée
        await task_turn.forget(A, CID)
        executor.packing.set()               # ce qui resterait irait à son terme
        await asyncio.gather(*(asyncio.all_tasks() - {asyncio.current_task()}),
                             return_exceptions=True)
    go(forgotten(new()))
    assert tasks.workspace(A, CID) is None


# ── les routes ──────────────────────────────────────────────────────────

@pytest.fixture
def page(ui, monkeypatch):
    """`ui` connecté ; les tâches lancées sont notées, pas menées."""
    login(ui)
    ui.started = []
    monkeypatch.setattr(task_turn, "start", ui.started.append)
    save_conv(digest(KEY))
    return ui


def test_la_page_lance_et_arrete_une_tache_de_sa_conversation(page):
    r = page.client.post("/ui/tasks", json={"conversation": CID, "prompt": "Fais f().",
                                            "minutes": 20})
    assert r.status_code == 201
    t = r.json()
    assert (t["status"], t["model"], t["conversation"]) == ("running", "essai/m", CID)
    assert [s["id"] for s in page.started] == [t["id"]]
    listed = page.client.get("/ui/tasks").json()
    assert listed["max_minutes"] == tasks.MAX_MINUTES and listed["max_running"] == tasks.MAX_RUNNING
    assert [x["id"] for x in listed["tasks"]] == [t["id"]]
    for shown in (t, listed["tasks"][0], page.client.get(f"/ui/tasks/{t['id']}").json()):
        assert not {"api_key_id", "rights", "account", "owner"} & set(shown), \
            "ni la clé ni les droits"
        assert KEY not in json.dumps(shown)
    r = page.client.post(f"/ui/tasks/{t['id']}/stop", json={})
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    assert page.client.post(f"/ui/tasks/{t['id']}/stop", json={}).status_code == 409


def test_la_page_refuse_une_tache_hors_regles(page, monkeypatch):
    save_conv(digest("sk-bob"), "b" * 16)
    for body, headers, status in (
            ({"conversation": "b" * 16, "prompt": "p", "minutes": 5}, {}, 404),
            ({"conversation": CID, "prompt": "p", "minutes": 5}, {"x-incognito": "1"}, 400),
            ({"conversation": CID, "prompt": "p", "minutes": 0}, {}, 400),
            ({"conversation": "../x", "prompt": "p", "minutes": 5}, {}, 400)):
        r = page.client.post("/ui/tasks", json=body, headers=headers)
        assert r.status_code == status, (body, headers)
    assert page.started == []
    for module in (tasks, chat_api):          # [tasks].enabled, [chat].hosted_tools
        everywhere(monkeypatch, module, "ENABLED", False)
        assert page.client.get("/ui/tasks").status_code == 404, module.__name__
        everywhere(monkeypatch, module, "ENABLED", True)


def test_supprimer_la_conversation_arrete_sa_tache(page):
    t = new(digest(KEY))
    assert page.client.delete(f"/ui/conversations/{CID}").json()["deleted"]
    got = tasks.get(digest(KEY), t["id"])
    assert (got["status"], got["error"]) == ("stopped", "conversation supprimée")


def test_la_page_telecharge_le_dossier_de_travail_de_sa_conversation(page, executor):
    """L'archive se liste et se télécharge (en pièce jointe, jamais
    affichée) ; celle d'un autre compte, non ; la conversation supprimée,
    l'archive est oubliée et son bac détruit."""
    me, bob = digest(KEY), digest("sk-bob")
    tasks.keep_workspace(me, CID, b"archive")
    tasks.keep_workspace(bob, "b" * 16, b"secret")
    assert set(page.client.get("/ui/tasks").json()["workspaces"]) == {CID}
    r = page.client.get(f"/ui/conversations/{CID}/workspace")
    assert r.status_code == 200 and r.content == b"archive"
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert page.client.get(f"/ui/conversations/{'b' * 16}/workspace").status_code == 404
    assert page.client.delete(f"/ui/conversations/{CID}").json()["deleted"]
    assert page.client.get(f"/ui/conversations/{CID}/workspace").status_code == 404
    assert executor.destroyed == [(me, code_execution.session_of(CID))]
    assert tasks.workspace(bob, "b" * 16) == b"secret"


def test_la_page_lit_en_direct_le_bac_de_sa_conversation(page, executor):
    """La vue en direct : les fichiers texte du bac de la conversation (un
    binaire écarté), l'intervalle de relecture ; jamais le bac d'un autre
    compte, même pour un même identifiant de conversation ; 503 si
    l'exécuteur ne répond pas."""
    me, bob = digest(KEY), digest("sk-bob")
    live = f"/ui/conversations/{CID}/workspace/live"
    assert page.client.get(live).json() == {"open": False, "files": [], "skipped": [],
                                            "refresh": task_routes.LIVE_REFRESH}
    executor.seed(bob, code_execution.session_of(CID), "secret.txt")
    assert page.client.get(live).json()["open"] is False, "le bac d'un autre compte"
    work = executor.seed(me, code_execution.session_of(CID), "main.rs")["dir"]
    (work / "src").mkdir()
    (work / "src" / "vol.rs").write_text("// cap au nord\n")
    (work / "capture.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00")
    got = page.client.get(live).json()
    assert got["open"] is True
    assert [(f["path"], f["content"]) for f in got["files"]] == [
        ("main.rs", "1"), ("src/vol.rs", "// cap au nord\n")]
    assert got["skipped"] == [{"name": "capture.png", "reason": "binary"}]
    save_conv(bob, "b" * 16)
    executor.seed(bob, code_execution.session_of("b" * 16), "secret.txt")
    assert page.client.get(f"/ui/conversations/{'b' * 16}/workspace/live").status_code == 404
    executor.broken = True
    assert page.client.get(live).status_code == 503


def test_un_autre_compte_ne_lit_ni_n_arrete_la_tache(page):
    t = tasks.create(digest("sk-bob"), {"conversation": CID, "prompt": "p", "model": "m",
                                        "minutes": 5})
    assert page.client.get(f"/ui/tasks/{t['id']}").status_code == 404
    assert page.client.post(f"/ui/tasks/{t['id']}/stop", json={}).status_code == 404
    assert page.client.get("/ui/tasks").json()["tasks"] == []
    assert tasks.get(digest("sk-bob"), t["id"])["status"] == "running"


def test_pendant_une_tache_la_page_n_ecrit_pas_dans_sa_conversation(page):
    new(digest(KEY))
    r = page.client.put(f"/ui/conversations/{CID}", json={"id": CID, "messages": []})
    assert r.status_code == 409 and r.json()["error"]["type"] == conversation_routes.BUSY
    r = page.client.post("/ui/chat/completions", headers={"x-conversation": CID}, json={
        "model": "essai/m", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 409 and not page.sent
    r = page.client.put("/ui/conversations/" + "d" * 16, json={"id": "d" * 16, "messages": []})
    assert r.status_code == 200, "une autre conversation reste libre"


def test_pendant_une_tache_la_page_renomme_sa_conversation(page):
    """Le titre seul change, même pendant une tâche, sur une nouvelle
    révision (la tâche relit avant d'écrire) ; le reste du document reste
    celui du proxy. Un autre compte ne renomme pas la conversation ; un
    titre vide est refusé."""
    me, bob = digest(KEY), digest("sk-bob")
    save_conv(me, messages=[{"id": "m1", "role": "user", "content": "x"}])
    save_conv(bob, "b" * 16)
    new(me)
    rev = conversations.get(me, CID)["rev"]
    r = page.client.patch(f"/ui/conversations/{CID}", json={"title": "  Moteur SQL  "})
    assert r.status_code == 200 and r.json()["rev"] == rev + 1
    doc = conversations.get(me, CID)
    assert (doc["title"], doc["messages"][0]["id"], doc["rev"]) == ("Moteur SQL", "m1", rev + 1)
    assert conversations.summaries(me, 5)[0]["title"] == "Moteur SQL"
    page.client.patch(f"/ui/conversations/{CID}", json={"title": "x" * 300})
    assert conversations.get(me, CID)["title"] == "x" * conversations.MAX_TITLE
    for body, status in (({"title": " "}, 400), ({}, 400), ({"title": 123}, 400)):
        assert page.client.patch(f"/ui/conversations/{CID}", json=body).status_code == status, body
    assert page.client.patch("/ui/conversations/" + "b" * 16, json={"title": "t"}).status_code == 404
    assert conversations.get(bob, "b" * 16)["title"] == "T", "celle de bob, intacte"


def test_sur_un_proxy_ouvert_pas_de_tache(proxy, monkeypatch):
    monkeypatch.setattr(auth, "PROXY_API_KEYS", [])
    hosted_chat(monkeypatch)
    r = proxy.client.post("/ui/tasks", json={"conversation": CID, "prompt": "p", "minutes": 5})
    assert r.status_code == 403
    for path in ("/ui/tasks", "/ui/tasks/x"):
        assert proxy.client.get(path).status_code == 403, path
