"""Les outils hébergés sur /v1/chat/completions (chat_api.py, et
endpoints.chat_hosted) : la route entière, par la fixture `proxy` de
conftest.py — seul l'envoi au backend est remplacé. Aucun réseau."""

import json
import re

import pytest

from fakes import (
    ANSWER_TURN, FOUND, QUERY, SEARCH_DOC, SEARCH_TURN,
    FakeUpstream, chat_doc, chat_post as post, chunk, everywhere,
    search_then_answer, sse, stream, tool_call, usage,
    thinking_search_then_answer, thoughts,
)
from llm_proxy import prompts
from llm_proxy.access import auth
from llm_proxy.upstream import relaying
from llm_proxy.surfaces import tool_loop
from llm_proxy.surfaces import chat_api as C
from llm_proxy.surfaces.chat_api.stream import CUT
from llm_proxy.upstream import backends
from llm_proxy.storage import files, stats
from llm_proxy import tools
from llm_proxy.tools import web_search

WEB = {"type": "web_search"}
URL = "https://github.com/ggml-org/llama.cpp/releases"
# La conversation des tests de mémoire : la question, et la réponse telle
# que le client la reçoit après SEARCH_TURN puis ANSWER_TURN.
Q1 = {"role": "user", "content": "Dernière version ?"}
A1 = {"role": "assistant", "content": "Je cherche.\n\nVoilà."}
Q2 = {"role": "user", "content": "Et la précédente ?"}


def fn(name):
    return {"type": "function", "function": {
        "name": name, "parameters": {"type": "object", "properties": {}}}}


def ask(proxy, messages, key=None, **extra):
    """Une requête de la conversation `messages`, outil déclaré. Par
    défaut le backend répond ANSWER_TURN (aucune recherche)."""
    if not proxy.replies:
        proxy.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    body = {"model": "essai/qwen", "stream": True, "tools": [WEB],
            "messages": messages, **extra}
    r = proxy.client.post(
        "/v1/chat/completions", json=body,
        headers={"Authorization": f"Bearer {key}"} if key else None)
    assert r.status_code == 200
    return proxy.sent[-1]["messages"]


def searched(proxy, messages=(Q1,), key=None):
    """Le tour d'une réponse AVEC recherche : après lui, l'échange caché
    de A1 est en mémoire."""
    proxy.replies = search_then_answer()
    return ask(proxy, list(messages), key)


def roles(messages) -> str:
    return " ".join(m["role"] for m in messages)


def blocks(raw: bytes) -> list[dict]:
    """Les blocs d'un flux rendu au client. Il finit par UN `[DONE]`."""
    lines = [b for b in raw.decode().split("\n\n") if b.startswith("data: ")]
    assert lines[-1] == "data: [DONE]" and raw.count(b"[DONE]") == 1
    return [json.loads(line[6:]) for line in lines[:-1]]


def deltas(docs: list[dict]) -> list[dict]:
    return [c["delta"] for d in docs for c in d["choices"]]


def test_request_without_declaration_is_relayed_unchanged(chat, monkeypatch):
    """Le même corps vers le backend (seul le préfixe du modèle est
    retiré), les mêmes octets vers le client, clé active ou non — et la clé
    inactive laisse passer jusqu'à la déclaration elle-même."""
    raws = []
    inner = relaying.send_upstream

    async def send_upstream(call, request, path, body):
        raws.append(body)
        return await inner(call, request, path, body)

    monkeypatch.setattr(relaying, "send_upstream", send_upstream)
    body = {"model": "essai/qwen", "messages": [{"role": "user", "content": "hé"}],
            "stream": True, "user": "web_search"}
    answer = stream(chunk({"role": "assistant", "content": "Bonjour"}),
                    chunk(finish="stop"), usage(7, 2))
    for enabled in (True, False):
        everywhere(monkeypatch, C, "ENABLED", enabled)
        chat.replies = [FakeUpstream(answer)]
        r = chat.client.post("/v1/chat/completions", json=body)
        sent = raws.pop()
        # Les accents partent en UTF-8, pas en «\u00e9».
        assert json.loads(sent) == {**body, "model": "qwen"} and "hé".encode() in sent
        assert r.content == answer
    # Clé inactive : la déclaration part telle quelle, c'est l'affaire du backend.
    chat.replies = [FakeUpstream(answer)]
    post(chat)
    assert chat.sent[-1]["tools"] == [WEB] and "stream_options" not in chat.sent[-1]
    assert not chat.hosted.runs and not chat.tool_lines


def test_declaration_is_replaced_by_the_hosted_functions(chat):
    names = lambda sent: [t["function"]["name"] for t in sent["tools"]]
    for extra, expected in (
        ({"tools": [fn("ls"), WEB]}, ["ls", "web_search", "web_fetch"]),
        ({"tools": [{"type": "web_search_preview"}]}, ["web_search", "web_fetch"]),
        # Le champ d'OpenAI pour ses modèles de recherche : un synonyme.
        ({"tools": [fn("ls")], "web_search_options": {}},
         ["ls", "web_search", "web_fetch"]),
        # Une fonction du client garde son nom.
        ({"tools": [fn("web_fetch"), WEB]}, ["web_fetch", "web_search"]),
    ):
        chat.replies = [FakeUpstream(stream(*ANSWER_TURN))]
        assert post(chat, **extra).status_code == 200
        sent = chat.sent[-1]
        assert names(sent) == expected and "web_search_options" not in sent
        assert all(t["type"] == "function" for t in sent["tools"])
        # Demandé au backend même si le client ne le demande pas : les stats.
        assert sent["stream_options"] == {"include_usage": True}
    # Sans `web_fetch` présenté, la recherche n'y renvoie pas.
    assert "web_fetch" not in sent["tools"][1]["function"]["description"]


def test_stream_of_two_upstream_turns_reads_as_one(chat):
    ups = search_then_answer()
    chat.replies = list(ups)
    r = post(chat, stream_options={"include_usage": True})
    assert r.status_code == 200
    docs = blocks(r.content)
    assert {d["id"] for d in docs} == {"chatcmpl-1"}
    assert [d["content"] for d in deltas(docs) if d.get("content")] == [
        "Je cherche.", "\n\nVoilà."]
    # L'appel hébergé n'arrive jamais au client ; une seule fin, un seul
    # usage : celui du dernier tour, le contexte occupé.
    assert not any("tool_calls" in d for d in deltas(docs))
    assert [c["finish_reason"] for d in docs for c in d["choices"]
            if c["finish_reason"]] == ["stop"]
    assert [d["usage"] for d in docs if d.get("usage")] == [{
        "prompt_tokens": 150, "completion_tokens": 5,
        "prompt_tokens_details": {"cached_tokens": 100},
        "completion_tokens_details": {"reasoning_tokens": 1}}]
    assert docs[-1]["choices"] == []
    # Le second envoi : le premier, plus l'appel et son résultat.
    one, two = chat.sent
    assert one["model"] == two["model"] == "qwen" and one["tools"] == two["tools"]
    call_id = two["messages"][-1]["tool_call_id"]
    assert two["messages"] == one["messages"] + [
        {"role": "assistant", "content": "Je cherche.", "tool_calls": [
            {"id": call_id, "type": "function", "function": {
                "name": "web_search", "arguments": QUERY}}]},
        {"role": "tool", "tool_call_id": call_id, "content": FOUND}]
    assert chat.hosted.runs == [
        ("web_search", {"query": "llama.cpp latest release"}, {})]
    # UNE ligne de requête, usage cumulé ; une ligne par exécution d'outil.
    assert len(chat.lines) == 1
    assert chat.lines[0][:5] == (
        "essai/qwen", "essai", "qwen", "/v1/chat/completions", 200)
    assert chat.lines[0][6:] == (250, 15, True, True, 140, 0.0)
    assert [line[:4] for line in chat.tool_lines] == [
        ("web_search", "/v1/chat/completions", "essai/qwen", "ok")]
    assert all(u.closed for u in ups)

    # Le client n'a pas demandé `include_usage` : pas de bloc d'usage.
    chat.replies = search_then_answer()
    assert not any("usage" in d for d in blocks(post(chat).content))


def test_json_mode(chat):
    chat.replies = search_then_answer(streamed=False)
    r = post(chat, stream=False)
    doc = r.json()
    assert r.status_code == 200 and doc["id"] == "chatcmpl-1"
    assert doc["choices"] == [{"finish_reason": "stop", "message": {
        "content": "Je cherche.\n\nVoilà."}}]
    assert doc["usage"] == {"prompt_tokens": 150, "completion_tokens": 5,
                            "prompt_tokens_details": {"cached_tokens": 100}}
    assert "stream_options" not in chat.sent[0]
    assert chat.sent[1]["messages"][-1]["content"] == FOUND
    assert len(chat.lines) == 1
    assert chat.lines[0][6:] == (250, 15, True, False, 140, 0.0)


def test_cited_sources_come_back_as_url_citations(chat, monkeypatch):
    """Une annotation par URL rendue par l'outil ET écrite par le modèle,
    en flux comme en JSON ; aucune avec [chat].annotations = false."""
    text = f"La b6789, voir {URL}."
    start = len("Je cherche.\n\nLa b6789, voir ")
    expected = [{"type": "url_citation", "url_citation": {
        "start_index": start, "end_index": start + len(URL), "url": URL,
        "title": "Releases · ggml-org/llama.cpp"}}]
    answer = (chunk({"content": text}), chunk(finish="stop"), usage(150, 5))

    chat.replies = [FakeUpstream(stream(*SEARCH_TURN)), FakeUpstream(stream(*answer))]
    docs = blocks(post(chat).content)
    assert [d["annotations"] for d in deltas(docs) if "annotations" in d] == [expected]
    assert docs[-1]["choices"][0]["finish_reason"] == "stop"

    replies = lambda: [FakeUpstream(SEARCH_DOC),
                       FakeUpstream(chat_doc({"content": text}, "stop", 150, 5))]
    chat.replies = replies()
    message = post(chat, stream=False).json()["choices"][0]["message"]
    assert message["annotations"] == expected
    assert message["content"][start:start + len(URL)] == URL

    everywhere(monkeypatch, C, "ANNOTATIONS", False)
    chat.replies = replies()
    assert "annotations" not in post(
        chat, stream=False).json()["choices"][0]["message"]


def test_mixed_turn_the_first_call_decides(chat):
    search = ("call_x", "web_search", "{\"query\":\"gufo\"}")
    ls = ("call_a", "ls", "{\"path\":\".\"}")
    turn = lambda *calls: stream(
        *[tool_call(i, *c) for i, c in enumerate(calls)],
        chunk(finish="tool_calls"), usage(10, 2))
    both = [fn("ls"), WEB]

    # Hébergé d'abord : exécuté, l'appel du client de ce tour n'est pas
    # transmis, le backend est relancé — et le modèle le réémet.
    chat.replies = [FakeUpstream(turn(search, ls)), FakeUpstream(turn(ls))]
    docs = blocks(post(chat, tools=both).content)
    calls = [tc for d in deltas(docs) for tc in d.get("tool_calls", [])]
    assert [(tc["index"], tc["id"], tc["function"]["name"]) for tc in calls] == [
        (0, "call_a", "ls")]
    assert docs[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert [m["role"] for m in chat.sent[1]["messages"]] == [
        "user", "assistant", "tool"]
    assert [tc["function"]["name"] for tc in
            chat.sent[1]["messages"][1]["tool_calls"]] == ["web_search"]
    assert len(chat.hosted.runs) == 1 and len(chat.sent) == 2

    # Client d'abord : son appel est déjà parti ; l'appel hébergé n'est
    # pas exécuté (le modèle le redemandera), un seul tour.
    chat.replies = [FakeUpstream(turn(ls, search, ls))]
    docs = blocks(post(chat, tools=both).content)
    calls = [tc for d in deltas(docs) for tc in d.get("tool_calls", [])]
    assert [(tc["index"], tc["function"]["name"]) for tc in calls] == [
        (0, "ls"), (1, "ls")]
    assert docs[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert len(chat.hosted.runs) == 1 and len(chat.sent) == 3

    # En JSON, la même règle.
    whole = lambda *calls: chat_doc({"content": None, "tool_calls": [
        {"id": i, "type": "function", "function": {"name": n, "arguments": a}}
        for i, n, a in calls]}, "tool_calls", 10, 2)
    chat.replies = [FakeUpstream(whole(search, ls)), FakeUpstream(whole(ls))]
    choice = post(chat, tools=both, stream=False).json()["choices"][0]
    assert [tc["id"] for tc in choice["message"]["tool_calls"]] == ["call_a"]
    assert choice["finish_reason"] == "tool_calls"
    assert len(chat.hosted.runs) == 2


def test_a_model_that_never_concludes_is_stopped(chat, monkeypatch):
    monkeypatch.setattr(tool_loop, "HOSTED_HARD_LIMIT", 3)
    chat.replies = [FakeUpstream(stream(
        tool_call(0, f"call_{i}", "web_search", "{\"query\":\"encore\"}"),
        chunk(finish="tool_calls"), usage(10, 1))) for i in range(5)]
    docs = blocks(post(chat, tool_choice="required").content)
    # Close sans lui : pas de `tool_calls` que le client ne saurait honorer.
    assert [c["finish_reason"] for d in docs for c in d["choices"]] == ["stop"]
    assert len(chat.sent) == 3 and len(chat.hosted.runs) == 3
    assert len(chat.lines) == 1 and chat.lines[0][6:8] == (30, 3)
    # `tool_choice` forcé : au premier tour seulement.
    assert [s["tool_choice"] for s in chat.sent] == ["required", "auto", "auto"]


def test_exhausted_tools_are_withdrawn_for_a_final_answer(chat, monkeypatch):
    """Budget épuisé : le tour suivant ne présente plus les outils à bout
    — le modèle ne peut que répondre, au lieu d'enchaîner des refus
    jusqu'à la limite dure et une réponse vide."""
    monkeypatch.setattr(tools, "MAX_CALLS", 2)
    search = lambda i: FakeUpstream(stream(
        tool_call(0, f"call_{i}", "web_search", "{\"query\":\"encore\"}"),
        chunk(finish="tool_calls"), usage(10, 1)))
    chat.replies = [search(0), search(1), FakeUpstream(stream(*ANSWER_TURN))]
    docs = blocks(post(chat, tool_choice="required").content)
    assert len(chat.hosted.runs) == 2 and len(chat.sent) == 3
    assert all("tools" in s for s in chat.sent[:2])
    assert "tools" not in chat.sent[2] and "tool_choice" not in chat.sent[2]
    # Le dernier appel a RÉUSSI (aucun refus lu) : le modèle apprend que
    # ses outils sont partis, sinon il écrirait l'appel en texte.
    last = chat.sent[2]["messages"][-1]
    assert last["role"] == "tool" and last["content"].endswith(prompts.text("tool_loop.budget_spent"))
    assert prompts.text("tool_loop.budget_spent") not in chat.sent[1]["messages"][-1]["content"]
    text = "".join(d.get("content") or "" for d in deltas(docs))
    assert text.endswith("Voilà.")


def test_failure_on_a_later_turn(chat):
    """En flux le 200 est parti : un bloc `error`, puis `[DONE]`. En JSON
    rien n'est parti : le vrai statut. La ligne de stats garde ce que le
    tour 1 a consommé. Un flux que le backend clôt sans `[DONE]` ni
    `finish_reason` est une réponse coupée : une erreur, pas une fin."""
    cut = lambda: FakeUpstream(sse(chunk({"content": "Voi"})))
    offline = (503, "backend_offline", "backend «essai» hors ligne")
    refused = lambda: FakeUpstream(json.dumps(
        {"error": {"message": "contexte dépassé"}}).encode(), status=400)
    for first, second, status, message in (
        (stream(*SEARCH_TURN), offline, 503, "backend «essai» hors ligne"),
        (stream(*SEARCH_TURN), refused(), 400, "contexte dépassé"),
        (SEARCH_DOC, offline, 503, "backend «essai» hors ligne"),
        (stream(*SEARCH_TURN), cut(), 502, CUT),
    ):
        chat.lines.clear()
        chat.replies = [FakeUpstream(first), second]
        streamed = first is not SEARCH_DOC
        r = post(chat, stream=streamed)
        last = blocks(r.content)[-1] if streamed else r.json()
        assert r.status_code == (200 if streamed else status)
        assert last["error"]["message"] == message
        assert len(chat.lines) == 1 and chat.lines[0][4] == status
        assert chat.lines[0][6:9] == (100, 10, True)

    # Un flux clos par l'un des deux seulement n'est pas coupé.
    for closed in (sse(*ANSWER_TURN), stream(chunk({"content": "Voilà."}))):
        chat.lines.clear()
        chat.replies = [FakeUpstream(stream(*SEARCH_TURN)), FakeUpstream(closed)]
        last = blocks(post(chat).content)[-1]
        assert "error" not in last and chat.lines[0][4] == 200, last

    # Erreur dès le PREMIER tour : le corps du backend, tel quel.
    body = b'{"error": {"message": "non"}}'
    chat.lines.clear()
    chat.replies = [FakeUpstream(body, status=500)]
    r = post(chat)
    assert r.status_code == 500 and r.content == body
    assert len(chat.lines) == 1 and chat.lines[0][4] == 500


def test_declared_but_disabled_tool_is_refused(chat):
    """Ni retiré en silence (le client croirait à une recherche), ni
    laissé au backend (son erreur ne dirait pas pourquoi) : un 400 qui
    nomme le réglage. Rien ne part."""
    chat.hosted = type(chat.hosted)(tools=[])  # aucun outil actif
    for extra in ({}, {"tools": [], "web_search_options": {}}):
        r = post(chat, **extra)
        assert r.status_code == 400
        assert "«web_search» déclaré mais désactivé" in r.json()["error"]["message"]
    assert not chat.sent and not chat.lines


def test_next_request_gets_the_hidden_exchange_back_byte_for_byte(chat):
    """L'objectif de la mémoire : ce que le backend reçoit à la requête
    suivante COMMENCE, à l'octet près, par ce qu'il a reçu au dernier
    tour de la boucle, suivi de ce qu'il a répondu à ce tour-là."""
    loop = searched(chat)
    last = chat.raws[-1]
    seen = last[:last.index(b'], "stream_options"')]   # jusqu'au résultat
    assert seen.endswith(json.dumps(loop[-1], ensure_ascii=False).encode())
    ask(chat, [Q1, A1, Q2])
    answer = json.dumps({"role": "assistant", "content": "Voilà."},
                        ensure_ascii=False).encode()
    assert chat.raws[-1].startswith(seen + b", " + answer + b", ")
    assert roles(chat.sent[-1]["messages"]) == "user assistant tool assistant user"

    # Ce qu'un client change sans changer la réponse : l'échange revient.
    for rewritten in (
        {"role": "assistant", "content": "Je cherche.\n\nVoilà.\n "},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Je cherche.\n\n"},
            {"type": "text", "text": "Voilà."}]},
        {**A1, "annotations": [], "reasoning_content": "hm"},
    ):
        sent = ask(chat, [{"role": "system", "content": "Il est 12 h 04."},
                          Q1, rewritten, Q2])
        assert sent[1:4] == loop and sent[5] == Q2
        # Son message, au texte du dernier tour ; ses champs sont gardés.
        assert sent[4] == {**rewritten, "content": "Voilà."}

    # En JSON aussi l'échange est rangé.
    chat.replies = search_then_answer(streamed=False)
    ask(chat, [Q2], stream=False)
    assert roles(ask(chat, [Q2, A1, Q1])) == "user assistant tool assistant user"


@pytest.mark.parametrize("streamed", [True, False])
def test_la_reflexion_suit_ses_tours(chat, monkeypatch, streamed):
    """Le modèle retrouve sa réflexion au tour suivant de la boucle, puis à la
    requête suivante, chacune avec son tour ; une API stricte n'en voit rien."""
    for template, looped, later in ((True, ["A"], ["A", "B"]), (False, [None], [None, None])):
        monkeypatch.setitem(backends.BACKENDS, "essai", backends.Backend("essai", {
            "url": "http://backend.invalid", "chat_template": template}))
        C.MEMORY.clear()
        chat.replies = thinking_search_then_answer(streamed)
        ask(chat, [Q1], stream=streamed)
        assert thoughts(chat.sent[-1]) == looped
        # Le client a reçu la réflexion des deux tours, d'un seul tenant.
        whole = {**A1, "reasoning_content": "AB" if streamed else "A\n\nB"}
        ask(chat, [Q1, whole, Q2])
        assert thoughts(chat.sent[-1]) == later


def test_une_api_stricte_ne_prend_pas_la_reflexion_gardee_en_memoire(chat, monkeypatch):
    """Deux recherches, une question à une API stricte, puis retour au
    backend à gabarit : chaque tour y retrouve la sienne, une seule fois."""
    for streamed in (True, False):
        C.MEMORY.clear()
        first, last = thinking_search_then_answer(streamed)
        second = thinking_search_then_answer(streamed)[0]
        chat.replies = [first, second, last]
        for template in (True, False, True):
            monkeypatch.setitem(backends.BACKENDS, "essai", backends.Backend("essai", {
                "url": "http://backend.invalid", "chat_template": template}))
            if chat.replies:
                r = chat.client.post("/v1/chat/completions", json={
                    "model": "essai/qwen", "stream": streamed, "tools": [WEB], "messages": [Q1]})
                content = "Je cherche.\n\nJe cherche.\n\nVoilà."
                assert streamed or r.json()["choices"][0]["message"]["content"] == content
            for whole, own in ((("AAB" if streamed else "A\n\nA\n\nB"), "B"),
                               (("AA" if streamed else "A\n\nA"), "")):
                ask(chat, [Q1, {"role": "assistant", "content": content,
                                "reasoning_content": whole}, Q2])
                assert thoughts(chat.sent[-1]) == (
                    ["A", "A", own] if template else [None] * 3)


def test_in_doubt_nothing_is_reinserted(chat, monkeypatch):
    """Réponse qui n'est plus celle rangée, historique amputé, entrée
    expirée, mémoire coupée, autre client : l'historique du client part
    tel quel, comme sans mémoire."""
    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
    for case, messages, setup in (
        ("texte changé", [Q1, {**A1, "content": "Voilà."}, Q2], None),
        ("pas que du texte", [Q1, {**A1, "content": [
            {"type": "text", "text": A1["content"]}, part]}, Q2], None),
        ("historique amputé", [A1, Q2], None),
        ("question changée", [{**Q1, "content": "Autre ?"}, A1, Q2], None),
        ("expirée", [Q1, A1, Q2], lambda: setattr(C.MEMORY, "ttl", -1)),
        ("[chat].memory = false", [Q1, A1, Q2],
         lambda: everywhere(monkeypatch, C, "MEMORY_ENABLED", False)),
    ):
        everywhere(monkeypatch, C, "MEMORY", C.Memory(8, 60, 100_000))
        searched(chat)
        if setup:
            setup()
        assert ask(chat, messages) == messages, case
        everywhere(monkeypatch, C, "MEMORY_ENABLED", True)

    # Cloisonnée par client dès que le proxy a des clés.
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["un", "deux"])
    searched(chat, key="un")
    assert ask(chat, [Q1, A1, Q2], key="deux") == [Q1, A1, Q2]
    assert len(ask(chat, [Q1, A1, Q2], key="un")) == 5


def test_two_hidden_exchanges_in_one_conversation(chat):
    """Chaque réponse a le sien, rangé sous ce que le CLIENT envoie — pas
    sous ce qui a été réinséré : le troisième tour retrouve les deux."""
    first = searched(chat)[1:]
    chat.replies = [
        FakeUpstream(stream(tool_call(0, "call_y", "web_fetch",
                                      json.dumps({"url": URL})),
                            chunk(finish="tool_calls"), usage(10, 1))),
        FakeUpstream(stream(chunk({"content": "Lu."}), chunk(finish="stop"),
                            usage(10, 1)))]
    ask(chat, [Q1, A1, Q2])
    last = chat.raws[-1]
    seen = last[:last.index(b'], "stream_options"')]
    second = chat.sent[-1]["messages"][-2:]
    assert [m["role"] for m in second] == ["assistant", "tool"]

    a2 = {"role": "assistant", "content": "Lu."}
    q3 = {"role": "user", "content": "Merci."}
    # (A1 revient cette fois avec une espace de fin : même message.)
    sent = ask(chat, [Q1, {**A1, "content": A1["content"] + " "}, Q2, a2, q3])
    assert sent == [Q1, *first, {**A1, "content": "Voilà."}, Q2, *second, a2, q3]
    assert chat.raws[-1].startswith(
        seen + b", " + json.dumps(a2).encode() + b", ")
    # Le premier a expiré ou est sorti de la borne : le second revient seul.
    del C.MEMORY._data[next(iter(C.MEMORY._data))]
    assert ask(chat, [Q1, A1, Q2, a2, q3]) == [Q1, A1, Q2, *second, a2, q3]


def test_restore_counts_what_it_reinserts(chat):
    """restore() compte les caractères qu'il réinsère (ctx.restored) : le
    chat de la page les retrouve dans x_hidden, pour sa jauge."""
    hidden = searched(chat)[1:]
    ctx = C.Context()
    assert C.restore({"messages": [Q1, A1, Q2]}, ctx, "") == 1
    assert ctx.restored == sum(C.memory._weight(m) for m in hidden) > 0


def test_without_declaration_the_history_is_not_read(chat, monkeypatch):
    """Un client qui cesse de déclarer l'outil repasse au relais brut :
    mêmes octets, la mémoire n'est pas consultée — et pas vidée : elle
    sert de nouveau s'il redéclare."""
    searched(chat)
    body = json.dumps({"model": "essai/qwen", "messages": [Q1, A1, Q2],
                       "stream": True}, ensure_ascii=False).encode()
    inner = C.restore
    everywhere(monkeypatch, C, "restore", None)     # appelée = 500
    chat.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    r = chat.client.post("/v1/chat/completions", content=body)
    # Seul le préfixe du backend est retiré du modèle.
    assert r.status_code == 200
    assert chat.raws[-1] == body.replace(b"essai/qwen", b"qwen")
    everywhere(monkeypatch, C, "restore", inner)
    assert len(ask(chat, [Q1, A1, Q2])) == 5


def test_memory_is_bounded():
    memory = C.Memory(2, 60, 100)
    exchange = lambda n: [{"role": "tool", "tool_call_id": "c", "content": "x" * n}]
    for key, n in (("a", 40), ("b", 40), ("c", 40), ("gros", 101)):
        memory.store(key, exchange(n), "fin")
    # 43 caractères par entrée : la troisième fait sortir la première
    # (borne en caractères), la quatrième dépasse à elle seule.
    assert [memory.recall(k) is not None for k in ("a", "b", "c", "gros")] == [
        False, True, True, False]
    assert (len(memory), memory.size) == (2, 86)
    memory.store("d", exchange(1), "")
    assert len(memory) == 2 and memory.recall("b") is None      # borne en entrées


def test_one_annotation_per_written_occurrence_of_a_source(chat):
    """`text.find` de chaque source annotait aussi une URL PRÉFIXE de
    celle que le modèle a écrite : deux annotations au même endroit."""
    repo = URL.removesuffix("/releases")
    archive = "https://web.archive.org/web/2026/" + URL
    found = lambda *urls: web_search.found("q", [
        tools.Source(u, f"T{i}") for i, u in enumerate(urls)])
    search = {"id": "c1", "function": {"name": "web_search", "arguments": QUERY}}
    fetch = {"id": "c2", "function": {"name": "web_fetch",
                                      "arguments": json.dumps({"url": URL})}}
    for case, sources, calls, text, expected in (
        ("préfixe d'une autre", (repo, URL), [search],
         f"Les releases sont à l'URL {URL}.", [URL]),
        ("deux sources, une URL", (URL,), [search, fetch],
         f"Voir {URL}", [URL]),
        ("accents, deux occurrences, les deux URL", (repo, URL), [search],
         f"Dépôt « à jour » : {repo}, releases ({URL}) — où ? {URL}/",
         [repo, URL, URL]),
        ("une URL plus longue qu'une source n'est pas elle", (repo,), [search],
         f"Voir {URL} et {repo}.git", []),
        ("une source à l'intérieur d'une autre", (URL, archive), [search],
         f"Copie : {archive}", [archive]),
    ):
        chat.hosted.result = found(*sources)
        chat.replies = [
            FakeUpstream(chat_doc({"content": "Je vérifie d'abord.",
                                   "tool_calls": calls}, "tool_calls", 1, 1)),
            FakeUpstream(chat_doc({"content": text}, "stop", 1, 1))]
        message = post(chat, stream=False).json()["choices"][0]["message"]
        cited = [a["url_citation"] for a in message.get("annotations", [])]
        assert [c["url"] for c in cited] == expected, case
        # Indices en caractères du contenu rendu, texte du premier tour
        # et ligne vide compris.
        assert message["content"] == "Je vérifie d'abord.\n\n" + text
        assert all(message["content"][c["start_index"]:c["end_index"]]
                   == c["url"] for c in cited), case
        assert [c["start_index"] for c in cited] == sorted(
            {c["start_index"] for c in cited}), case


def test_responses_shaped_tool_choice_names_the_hosted_function(chat):
    forced = {"type": "function", "function": {"name": "web_search"}}
    for choice in (WEB, {"type": "web_search_preview"}):
        chat.replies = search_then_answer()
        assert post(chat, tool_choice=choice).status_code == 200
        assert [s["tool_choice"] for s in chat.sent[-2:]] == [forced, "auto"]
    sent = len(chat.sent)
    for extra, reason in (
        ({"tools": [fn("ls")]}, "ne déclare pas"),
        ({"tools": [fn("web_search"), fn("web_fetch"), WEB]}, "ne déclare pas"),
    ):
        r = post(chat, **{"tool_choice": WEB, **extra})
        assert r.status_code == 400 and reason in r.json()["error"]["message"]
    chat.hosted = type(chat.hosted)(tools=[])  # aucun outil actif
    r = post(chat, tool_choice=WEB, tools=[fn("ls")])
    assert r.status_code == 400 and "désactivé" in r.json()["error"]["message"]
    assert len(chat.sent) == sent


# ── présentation d'office ([chat].always) ───────────────────────────────

def bare(chat, **extra):
    """Une requête qui ne déclare RIEN : celle d'une interface de chat.
    Rend la réponse et les octets envoyés par le client."""
    body = json.dumps({"model": "essai/qwen", "stream": True,
                       "messages": [Q1], **extra}, ensure_ascii=False).encode()
    return chat.client.post("/v1/chat/completions", content=body), body


def test_always_presents_the_hosted_tools_to_a_request_that_declares_nothing(
        chat, monkeypatch):
    """[chat].always : mêmes fonctions, même boucle, mêmes annotations et
    même mémoire qu'une requête qui déclare. Un nom que le registre n'a
    pas (encore) est passé."""
    everywhere(monkeypatch, C, "ALWAYS", ["web_search", "ocr", "web_fetch"])
    names = lambda sent: [t["function"]["name"] for t in sent["tools"]]
    forced = {"type": "function", "function": {"name": "ls"}}
    for extra, expected in (
        ({}, ["web_search", "web_fetch"]),
        # À la suite des outils du client.
        ({"tools": [fn("ls")]}, ["ls", "web_search", "web_fetch"]),
        # Déclaré aussi : une fois, à la place de la déclaration.
        ({"tools": [WEB, fn("ls")]}, ["web_search", "web_fetch", "ls"]),
        ({"tools": [fn("ls")], "web_search_options": {}},
         ["ls", "web_search", "web_fetch"]),
        # Une fonction du client garde son nom : l'autre outil seul.
        ({"tools": [fn("web_search")]}, ["web_search", "web_fetch"]),
        # Le `tool_choice` du client est le sien.
        ({"tools": [fn("ls")], "tool_choice": forced},
         ["ls", "web_search", "web_fetch"]),
        ({"tool_choice": "required"}, ["web_search", "web_fetch"]),
        ({"tool_choice": WEB}, ["web_search", "web_fetch"]),
    ):
        chat.replies = [FakeUpstream(stream(*ANSWER_TURN))]
        assert bare(chat, **extra)[0].status_code == 200
        sent = chat.sent[-1]
        assert names(sent) == expected, extra
        assert sent["stream_options"] == {"include_usage": True}
        choice = extra.get("tool_choice")
        assert sent.get("tool_choice") == (
            {"type": "function", "function": {"name": "web_search"}}
            if choice == WEB else choice)
    # La fonction homonyme du client part telle quelle, et reste la sienne.
    chat.replies = [FakeUpstream(stream(*SEARCH_TURN))]
    r, _ = bare(chat, tools=[fn("web_search")])
    assert chat.sent[-1]["tools"][0] == fn("web_search")
    assert "web_search" not in chat.sent[-1]["tools"][1]["function"]["description"]
    assert [tc["id"] for d in deltas(blocks(r.content))
            for tc in d.get("tool_calls", []) if "id" in tc] == ["call_x"]
    assert not chat.hosted.runs

    # La boucle, en flux : appel caché, exécuté, compté ; puis la mémoire.
    chat.lines.clear()
    chat.replies = search_then_answer()
    docs = blocks(bare(chat)[0].content)
    assert not any("tool_calls" in d for d in deltas(docs))
    assert "".join(d.get("content") or "" for d in deltas(docs)) == A1["content"]
    assert not any("usage" in d for d in docs)
    assert chat.hosted.runs == [
        ("web_search", {"query": "llama.cpp latest release"}, {})]
    assert len(chat.lines) == 1 and chat.lines[0][6:] == (250, 15, True, True, 140, 0.0)
    assert [line[:4] for line in chat.tool_lines] == [
        ("web_search", "/v1/chat/completions", "essai/qwen", "ok")]
    chat.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    bare(chat, messages=[Q1, A1, Q2])
    assert roles(chat.sent[-1]["messages"]) == "user assistant tool assistant user"

    # En JSON, avec les annotations.
    text = f"Voir {URL}."
    chat.replies = [FakeUpstream(SEARCH_DOC),
                    FakeUpstream(chat_doc({"content": text}, "stop", 150, 5))]
    message = bare(chat, stream=False)[0].json()["choices"][0]["message"]
    assert message["content"] == "Je cherche.\n\n" + text
    assert [a["url_citation"]["url"] for a in message["annotations"]] == [URL]
    assert "tool_calls" not in message and "stream_options" not in chat.sent[-1]

    # /healthz dit ce qui est présenté à l'instant : les outils ACTIFS.
    monkeypatch.setattr(tools, "enabled", lambda offer=None: [web_search.TOOL])
    assert chat.client.get("/healthz").json()["chat"]["always"] == ["web_search"]


def test_always_leaves_these_requests_untouched(chat, monkeypatch):
    """Ce à quoi rien n'est présenté d'office repart en relais brut : les
    octets du client (au préfixe du modèle près), ceux du backend, et un
    appel `web_search` du modèle est celui du client."""
    upstream = stream(*SEARCH_TURN)
    always = ["web_search", "web_fetch"]
    backend = backends.BACKENDS["essai"]
    for case, extra, setup in (
        ("[chat].always vide (le défaut)", {},
         lambda: everywhere(monkeypatch, C, "ALWAYS", [])),
        ("tool_choice none", {"tools": [fn("ls")], "tool_choice": "none"}, None),
        # Une déclaration y est refusée ; ici le client n'a rien déclaré.
        ("n > 1", {"n": 2}, None),
        # Un client qui apporte ses propres `web_search` / `web_fetch`.
        ("noms pris par le client",
         {"tools": [fn("web_search"), fn("web_fetch")]}, None),
        ("modèle qui n'est pas de conversation", {},
         lambda: monkeypatch.setattr(backend, "model_types",
                                     {"qwen": "text-to-image"})),
        # Le modèle de tâches d'une interface : motif sur le nom préfixé.
        ("modèle de [chat].always_except", {},
         lambda: everywhere(monkeypatch, C, "ALWAYS_EXCEPT",
                                     ["autre/*", "essai/qw*"])),
        ("outils inactifs", {},
         lambda: setattr(chat, "hosted", type(chat.hosted)(tools=[]))),
        ("[chat].hosted_tools = false", {},
         lambda: everywhere(monkeypatch, C, "ENABLED", False)),
    ):
        hosted = chat.hosted
        everywhere(monkeypatch, C, "ALWAYS", always)
        if setup:
            setup()
        chat.replies = [FakeUpstream(upstream)]
        r, body = bare(chat, **extra)
        assert r.status_code == 200 and r.content == upstream, case
        assert chat.raws[-1] == body.replace(b"essai/qwen", b"qwen"), case
        assert not hosted.runs and not chat.replies, case
        chat.hosted = hosted
        everywhere(monkeypatch, C, "ENABLED", True)
        monkeypatch.setattr(backend, "model_types", {})
        everywhere(monkeypatch, C, "ALWAYS_EXCEPT", [])
    # Un modèle que le catalogue dit de conversation, ou qu'il ne connaît
    # pas, les reçoit.
    for types in ({"qwen": "image-text-to-text"}, {"autre": "text-to-image"}):
        monkeypatch.setattr(backend, "model_types", types)
        chat.replies = [FakeUpstream(stream(*ANSWER_TURN))]
        bare(chat)
        assert len(chat.sent[-1]["tools"]) == 2
    # Un modèle excepté ne reçoit rien D'OFFICE ; ce que le client lui
    # déclare reste honoré. Un motif qui ne couvre pas son nom ne l'exclut
    # pas.
    everywhere(monkeypatch, C, "ALWAYS_EXCEPT", ["essai/qwen"])
    chat.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    bare(chat, tools=[WEB])
    assert len(chat.sent[-1]["tools"]) == 2
    everywhere(monkeypatch, C, "ALWAYS_EXCEPT", ["qwen", "essai/qwen-*"])
    chat.replies = [FakeUpstream(stream(*ANSWER_TURN))]
    bare(chat)
    assert len(chat.sent[-1]["tools"]) == 2


# ── fichiers rendus et session (code_execution) ─────────────────────────

def test_files_come_back_as_links_and_the_session_follows_the_conversation(
        chat, monkeypatch):
    """Un outil qui rend des fichiers (Result.files) : le proxy les range
    et écrit leurs liens à la FIN de la réponse, en flux comme en JSON ;
    la réponse ainsi complétée est celle que la mémoire reconnaît, et la
    session de l'outil (Call.session) est la même à la requête suivante."""
    monkeypatch.setattr(files, "PUBLIC_URL", "https://proxy.test")
    monkeypatch.setattr(files, "STORE", files.Store(60, 10_000, 5_000))
    png = b"\x89PNG\r\n\x1a\n" + bytes(8)
    sessions = []

    class Trace(type(chat.hosted.by_name["web_search"])):
        async def run(self, args, call):
            sessions.append(call.session)
            return tools.Result("Exit code: 0", files=(
                tools.Artifact("courbe.png", "image/png", png),
                tools.Artifact("table.csv", "text/csv", b"a,b\n")))

    chat.hosted.by_name["web_search"] = Trace()

    def links():
        a, b = files.STORE._data.values()
        return (f"[![courbe.png](https://proxy.test/v1/files/{a.token}/courbe.png)]"
                f"(https://proxy.test/v1/files/{a.token}/courbe.png)"
                f"\n\n[table.csv](https://proxy.test/v1/files/{b.token}/table.csv)")

    # En flux : un delta de contenu de plus, avant le bloc de fin.
    chat.replies = search_then_answer()
    r = post(chat)
    docs = blocks(r.content)
    text = "".join(d.get("content") or "" for d in deltas(docs))
    assert text == "Je cherche.\n\nVoilà.\n\n" + links()
    assert docs[-1]["choices"][0]["finish_reason"] == "stop"
    # Le fichier se télécharge par son lien, sans clé ; pas sous un autre nom.
    token = next(iter(files.STORE._data))
    got = chat.client.get(f"/v1/files/{token}/courbe.png")
    assert (got.status_code, got.content) == (200, png)
    assert got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert chat.client.get(f"/v1/files/{token}/autre.png").status_code == 404

    # Requête suivante : le client renvoie la réponse AVEC les liens ;
    # l'échange caché est reconnu, le backend relit son texte SANS eux,
    # et l'outil retrouve sa session.
    chat.replies = search_then_answer()
    sent = ask(chat, [Q1, {"role": "assistant", "content": text}, Q2])
    assert roles(sent[:5]) == "user assistant tool assistant user"
    assert sent[3]["content"] == "Voilà."
    assert len(sessions) == 2 and sessions[0] == sessions[1] != ""
    # Une AUTRE conversation : une autre session.
    searched(chat, [{"role": "user", "content": "Autre sujet"}])
    assert sessions[2] not in ("", sessions[0])

    # En JSON : les liens à la fin du contenu.
    files.STORE.clear()
    chat.replies = search_then_answer(streamed=False)
    r = post(chat, stream=False)
    assert r.json()["choices"][0]["message"]["content"] == \
        "Je cherche.\n\nVoilà.\n\n" + links()

    # Proxy à clés : le LIEN seul se lit sans clé (un navigateur n'en
    # envoie pas), en lecture seulement ; tout le reste la demande.
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["k"])
    token = next(iter(files.STORE._data))
    link = f"/v1/files/{token}/courbe.png"
    assert chat.client.get(link).status_code == 200
    assert chat.client.head(link).status_code == 200
    assert chat.client.post(link).status_code == 401
    for path in ("/v1/files/", f"/v1/files/{token}", link + "/x", "/v1/tools"):
        assert chat.client.get(path).status_code == 401, path


def test_a_file_returned_several_times_has_one_link_to_its_last_version(
        chat, monkeypatch):
    """Un fichier réécrit d'un appel à l'autre (même nom) : un seul lien à
    la fin de la réponse, vers sa dernière version, à la place de la
    dernière écriture."""
    monkeypatch.setattr(files, "PUBLIC_URL", "https://proxy.test")
    monkeypatch.setattr(files, "STORE", files.Store(60, 10_000, 5_000))
    versions = iter([("engine.py", b"v1"), ("notes.md", b"n"), ("engine.py", b"v2")])

    class Writer(type(chat.hosted.by_name["web_search"])):
        async def run(self, args, call):
            name, data = next(versions)
            return tools.Result("ok", files=(tools.Artifact(name, "text/plain", data),))

    chat.hosted.by_name["web_search"] = Writer()
    chat.replies = [FakeUpstream(stream(*SEARCH_TURN)) for _ in range(3)] \
        + [FakeUpstream(stream(*ANSWER_TURN))]
    text = "".join(d.get("content") or "" for d in deltas(blocks(post(chat).content)))
    links = re.findall(r"\[([^\]]+)\]\(https://proxy\.test([^)]+)\)", text)
    assert [name for name, _ in links] == ["notes.md", "engine.py"], text
    assert chat.client.get(links[1][1]).content == b"v2"
