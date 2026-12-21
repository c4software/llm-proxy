"""Un backend OpenAI dont le `content` arrive en liste de morceaux
(Mistral : texte et réflexion) : ramené à une chaîne, la réflexion en
`reasoning_content`, en flux comme en JSON, en relais brut comme dans la
boucle des outils hébergés ; un contenu ordinaire passe octet pour octet.
Et le chat d'un modèle que chat/completions ne sert pas en entier, passé
par /v1/responses (upstream/responses.py).
Le backend est simulé (httpx2.MockTransport), tout le reste du proxy
tourne."""

import json

import httpx2
import pytest

from fakes import chat_doc, chunk, fake_backend, hosted_chat, stream, tool_call, usage
from llm_proxy.access import auth
from llm_proxy.upstream import openai, relaying

REAL_SEND = relaying.send_upstream


def thinking(text):
    return {"type": "thinking", "thinking": [{"type": "text", "text": text}]}


def text(value):
    return {"type": "text", "text": value}


class Pieces(httpx2.AsyncByteStream):
    """Un corps livré par morceaux de `size` octets, comme sur le réseau :
    des lignes (et des caractères UTF-8) coupées entre deux morceaux ;
    `cut` : la connexion coupée après eux."""

    def __init__(self, data: bytes, size: int, cut: bool = False):
        self.data, self.size, self.cut = data, size, cut

    async def __aiter__(self):
        for i in range(0, len(self.data), self.size):
            yield self.data[i:i + self.size]
        if self.cut:
            raise httpx2.ReadError("coupé")


@pytest.fixture
def mistral(proxy, monkeypatch):
    """Le proxy et un backend « mistral » au transport simulé : `replies`
    ((statut, corps, type) dans l'ordre), `sent` (les corps reçus)."""
    hosted_chat(monkeypatch)
    monkeypatch.setattr(relaying, "send_upstream", REAL_SEND)
    proxy.replies, proxy.sent = [], []

    def handler(request):
        if request.method == "GET":
            return httpx2.Response(200, json={"data": [{"id": "m"}]})
        proxy.sent.append(json.loads(request.content))
        status, body, kind = proxy.replies.pop(0)
        return httpx2.Response(status, stream=Pieces(body, 7),
                               headers={"content-type": kind})

    fake_backend(monkeypatch, "mistral", {"url": "https://api.mistral.test"}, handler)
    return proxy


def ask(env, stream_=True, **extra):
    return env.client.post("/v1/chat/completions", json={
        "model": "mistral/m", "stream": stream_,
        "messages": [{"role": "user", "content": "q"}], **extra})


def deltas(raw: bytes) -> list[dict]:
    docs = [json.loads(line[6:]) for line in raw.decode().split("\n")
            if line.startswith("data: {")]
    return [c["delta"] for d in docs for c in d.get("choices") or ()]


SSE = "text/event-stream"


def test_la_reflexion_en_morceaux_devient_reasoning_content(mistral):
    """Relais brut, en flux (lignes coupées au milieu du JSON et d'un
    caractère accentué) puis en JSON : la réflexion arrive en
    `reasoning_content`, le texte en chaîne ; [DONE] et `usage` restent."""
    mistral.replies.append((200, stream(
        chunk({"role": "assistant", "content": [thinking("Je réfléchis…")]}),
        chunk({"content": [thinking(" encore"), text("Réponse é")]}),
        chunk({"content": [text("tée.")]}, "stop"),
        usage(10, 4)), SSE))
    r = ask(mistral)
    assert r.status_code == 200, r.text
    got = deltas(r.content)
    assert "".join(d.get("reasoning_content", "") for d in got) == "Je réfléchis… encore"
    assert "".join(d.get("content") or "" for d in got) == "Réponse étée."
    assert all(not isinstance(d.get("content"), list) for d in got)
    assert r.content.endswith(b"data: [DONE]\n\n") and b'"usage"' in r.content

    # Un emoji coupé entre deux deltas (substitut isolé), une dernière
    # ligne sans fin de ligne : le flux va jusqu'au bout.
    mistral.replies.append((200, b'data: {"choices": [{"delta": {"content": '
                            b'[{"type": "text", "text": "a\\ud83d"}]}}]}\n\n'
                            b'data: {"choices": [{"delta": {"content": '
                            b'[{"type": "text", "text": "b"}]}}]}', SSE))
    got = deltas(ask(mistral).content)
    assert "".join(d["content"] for d in got) == "a\ud83db"

    mistral.replies.append((200, chat_doc(
        {"role": "assistant", "content": [thinking("Hmm."), text("Oui.")]}, "stop", 3, 1),
        "application/json"))
    msg = ask(mistral, stream_=False).json()["choices"][0]["message"]
    assert (msg["reasoning_content"], msg["content"]) == ("Hmm.", "Oui.")


def test_un_contenu_ordinaire_passe_octet_pour_octet(mistral):
    """Des chaînes (llama.cpp), des fins de ligne `\\r\\n`, un commentaire :
    le flux rendu est celui de l'amont. Une erreur, ou une autre route que
    chat/completions, dont le corps a un `content` en liste aussi."""
    raw = (b": ping\r\n\r\n"
           + stream(chunk({"content": "Bonjour é"}), chunk({}, "stop")).replace(b"\n", b"\r\n"))
    mistral.replies.append((200, raw, SSE))
    assert ask(mistral).content == raw
    listed = b'{"choices": [{"message": {"content": [{"type": "text", "text": "x"}]}}]}'
    mistral.replies.append((400, listed, "application/json"))
    r = ask(mistral, stream_=False)
    assert r.status_code == 400 and r.content == listed
    mistral.replies.append((200, listed, "application/json"))
    r = mistral.client.post("/v1/completions", json={"model": "mistral/m", "prompt": "q"})
    assert r.status_code == 200 and r.content == listed


def test_les_formes_de_morceaux():
    """Mélange, liste vide, null, référence, type inconnu, réflexion en
    chaîne, plusieurs choix : en flux (delta) comme en JSON (message)."""
    cases = {
        "mélange": ([thinking("a"), text("b"), text("c")],
                    {"reasoning_content": "a", "content": "bc"}),
        "liste vide": ([], {}),
        "réflexion seule": ([thinking("a")], {"reasoning_content": "a"}),
        "réflexion en chaîne": ([{"type": "thinking", "thinking": "a"}],
                                {"reasoning_content": "a"}),
        "référence et inconnu": ([{"type": "reference", "reference_ids": [1]},
                                  {"type": "image_url"}, text("b")], {"content": "b"}),
        "réflexion mal formée": ([{"type": "thinking", "thinking": 5}, text("b")],
                                 {"content": "b"}),
    }
    for case, (content, expected) in cases.items():
        doc = {"choices": [{"delta": {"content": content}}, {"delta": {"content": "x"}}]}
        assert openai.normalize(doc, "delta"), case
        assert doc["choices"] == [{"delta": expected}, {"delta": {"content": "x"}}], case
        doc = {"choices": [{"message": {"content": content}}]}
        openai.normalize(doc, "message")
        assert doc["choices"][0]["message"] == {"content": None, **expected}, case
    for case, doc in (("null", {"choices": [{"delta": {"content": None}}]}),
                      ("chaîne", {"choices": [{"delta": {"content": "x"}}]}),
                      ("sans choix", {"error": {"content": []}})):
        assert not openai.normalize(doc, "delta"), case


def test_la_boucle_des_outils_lit_le_texte_en_morceaux(mistral):
    """Outils hébergés : le texte en morceaux du premier tour revient au
    modèle au second, sans réflexion ni champs de gabarit (backend sans
    `chat_template`) ; la réponse finale arrive au client."""
    for streamed in (True, False):
        if streamed:
            mistral.replies += [
                (200, stream(
                    chunk({"content": [thinking("Chercher."), text("Je cherche.")]}),
                    tool_call(0, "call_x", "web_search", '{"query": "llama"}'),
                    chunk(finish="tool_calls"), usage(10, 2)), SSE),
                (200, stream(chunk({"content": [text("Voilà.")]}), chunk(finish="stop"),
                             usage(20, 2)), SSE)]
        else:
            mistral.replies += [
                (200, chat_doc({"content": [thinking("Chercher."), text("Je cherche.")],
                                "tool_calls": [{"id": "call_x", "type": "function",
                                                "function": {"name": "web_search",
                                                             "arguments": '{"query": "llama"}'}}]},
                               "tool_calls", 10, 2), "application/json"),
                (200, chat_doc({"content": [text("Voilà.")]}, "stop", 20, 2),
                 "application/json")]
        r = ask(mistral, stream_=streamed, tools=[{"type": "web_search"}],
                chat_template_kwargs={"enable_thinking": True})
        assert r.status_code == 200, r.text
        answer = ("".join(d.get("content") or "" for d in deltas(r.content)) if streamed
                  else r.json()["choices"][0]["message"]["content"])
        assert answer.endswith("Voilà."), (streamed, answer)
        second = mistral.sent[-1]
        assistant = [m for m in second["messages"] if m["role"] == "assistant"]
        assert assistant[-1]["content"] == "Je cherche.", streamed
        assert "chat_template_kwargs" not in second, streamed
        assert not any(k.startswith("reasoning") for m in second["messages"] for k in m), streamed


# ── par /v1/responses ───────────────────────────────────────────────────

REDIRECT = json.dumps({"error": {
    "message": "Function tools with reasoning_effort are not supported for gpt-x in "
               "/v1/chat/completions. To use function tools, use /v1/responses or set "
               "reasoning_effort to 'none'.",
    "type": "invalid_request_error", "param": "reasoning_effort", "code": None}}).encode()


@pytest.fixture
def gpt(proxy, monkeypatch):
    """Le proxy et un backend « oa » au transport simulé : `catalog` (ses
    modèles), `replies` ((statut, corps, type) dans l'ordre), `sent`
    ((chemin, corps) reçus)."""
    hosted_chat(monkeypatch)
    monkeypatch.setattr(relaying, "send_upstream", REAL_SEND)
    proxy.catalog = [{"id": "gpt-x"}]
    proxy.replies, proxy.sent = [], []

    def handler(request):
        if request.method == "GET":
            return httpx2.Response(200, json={"data": proxy.catalog})
        proxy.sent.append((request.url.path, json.loads(request.content)))
        status, body, kind = proxy.replies.pop(0)
        return httpx2.Response(status, stream=body if isinstance(body, Pieces)
                               else Pieces(body, 9),
                               headers={"content-type": kind,
                                        "x-ratelimit-limit-requests": "500",
                                        "x-ratelimit-remaining-requests": "499"})

    fake_backend(monkeypatch, "oa", {"url": "https://api.openai.test", "api_key": "sk-oa"},
                 handler)
    return proxy


def sse(*events) -> bytes:
    return b"".join(b"event: " + e["type"].encode() + b"\ndata: "
                    + json.dumps(e).encode() + b"\n\n" for e in events)


TOOLS = [{"type": "function", "function": {
    "name": "lire", "description": "Lit un fichier.",
    "parameters": {"type": "object", "properties": {"chemin": {"type": "string"}}}}}]


def asked(env, model="oa/gpt-x", stream_=False, key=None, **extra):
    return env.client.post("/v1/chat/completions", headers={
        "Authorization": f"Bearer {key}"} if key else {}, json={
        "model": model, "stream": stream_, "temperature": 0.2, **extra,
        "messages": extra.get("messages") or [
            {"role": "system", "content": "Sois bref."},
            {"role": "user", "content": [
                {"type": "text", "text": "Lis a.txt"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]})


def test_un_refus_qui_renvoie_vers_responses_y_rejoue_la_requete(gpt, monkeypatch):
    """chat/completions refuse outils et réflexion ensemble en renvoyant
    vers /v1/responses : la requête y est rejouée, traduite, et la réponse
    revient au client en chat/completions ; le modèle y passe ensuite
    directement, la réflexion rejouée pour le même client seulement. Un
    autre 400 arrive tel quel au client."""
    done = {"id": "resp_1", "object": "response", "status": "completed", "model": "gpt-x",
            "output": [
                {"type": "reasoning", "id": "rs_1", "encrypted_content": "CHIFFRE",
                 "summary": [{"type": "summary_text", "text": "Il faut lire."}]},
                {"type": "message", "role": "assistant",
                 "content": [{"type": "output_text", "text": "Je lis."}]},
                {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "lire",
                 "arguments": '{"chemin": "a.txt"}'}],
            "usage": {"input_tokens": 120, "output_tokens": 30,
                      "input_tokens_details": {"cached_tokens": 100},
                      "output_tokens_details": {"reasoning_tokens": 12}}}
    gpt.replies += [(400, REDIRECT, "application/json"),
                    (200, json.dumps(done).encode(), "application/json")]
    r = asked(gpt, tools=TOOLS, reasoning_effort="high", max_tokens=500)
    assert r.status_code == 200, r.text
    choice = r.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert (choice["message"]["content"], choice["message"]["reasoning_content"]) == \
        ("Je lis.", "Il faut lire.")
    assert choice["message"]["tool_calls"] == [{"id": "call_1", "type": "function", "function": {
        "name": "lire", "arguments": '{"chemin": "a.txt"}'}}]
    assert r.json()["usage"]["prompt_tokens_details"]["cached_tokens"] == 100
    assert [p for p, _ in gpt.sent] == ["/v1/chat/completions", "/v1/responses"]
    body = gpt.sent[1][1]
    assert body == {
        "model": "gpt-x", "store": False, "instructions": "Sois bref.",
        "input": [{"role": "user", "content": [
            {"type": "input_text", "text": "Lis a.txt"},
            {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}]}],
        "max_output_tokens": 500,
        "tools": [{"type": "function", "name": "lire", "description": "Lit un fichier.",
                   "parameters": TOOLS[0]["function"]["parameters"], "strict": False}],
        "reasoning": {"effort": "high", "summary": "auto"},
        "include": ["reasoning.encrypted_content"]}, "sans temperature, réflexion demandée"

    # Le tour suivant : direct par /v1/responses, la réflexion chiffrée
    # rejouée devant l'appel qu'elle précédait.
    gpt.replies.append((200, json.dumps({**done, "output": [
        {"type": "message", "content": [{"type": "output_text", "text": "Fini."}]}]}).encode(),
        "application/json"))
    history = [{"role": "user", "content": "Lis a.txt"},
               {**choice["message"], "reasoning_content": None},
               {"role": "tool", "tool_call_id": "call_1", "content": "contenu"}]
    r = asked(gpt, tools=TOOLS, reasoning_effort="high", messages=history)
    assert r.json()["choices"][0]["message"]["content"] == "Fini."
    path, body = gpt.sent[-1]
    assert path == "/v1/responses"
    assert body["input"][1:] == [
        {"type": "reasoning", "id": "rs_1", "encrypted_content": "CHIFFRE",
         "summary": [{"type": "summary_text", "text": "Il faut lire."}]},
        {"role": "assistant", "content": "Je lis."},
        {"type": "function_call", "call_id": "call_1", "name": "lire",
         "arguments": '{"chemin": "a.txt"}'},
        {"type": "function_call_output", "call_id": "call_1", "output": "contenu"}]

    # Un autre client qui reprend le même id d'appel : rien de la réflexion
    # du premier.
    monkeypatch.setattr(auth, "PROXY_API_KEYS", ["sk-autre"])
    gpt.replies.append((200, json.dumps({**done, "output": []}).encode(), "application/json"))
    r = asked(gpt, tools=TOOLS, reasoning_effort="high", messages=history, key="sk-autre")
    assert r.status_code == 200, r.text
    assert "CHIFFRE" not in json.dumps(gpt.sent[-1][1])
    monkeypatch.setattr(auth, "PROXY_API_KEYS", [])

    other = b'{"error": {"message": "context too long", "type": "invalid_request_error"}}'
    gpt.replies.append((400, other, "application/json"))
    r = asked(gpt, model="oa/gpt-y")
    assert (r.status_code, r.content) == (400, other)
    assert gpt.sent[-1][0] == "/v1/chat/completions"


def test_le_flux_de_responses_devient_celui_de_chat(gpt):
    """En flux, coupé en morceaux : rôle, résumé de réflexion (ses parties
    séparées), texte, appel d'outil et ses arguments, fin `tool_calls`,
    usage, [DONE] ; la réflexion chiffrée des éléments finis est rejouée au
    tour suivant. Une réponse coupée par la borne de sortie finit sur
    `length`, même au milieu d'un appel ; un flux coupé avant sa fin ou en
    échec, et une réponse JSON en échec ou coupée (alors rendue en 502),
    sur une erreur comptée 502."""
    gpt.catalog = [{"id": "gpt-x", "api": {"responses": {}}}]
    call = {"type": "function_call", "id": "fc_1", "call_id": "call_9", "name": "lire",
            "arguments": ""}
    thought = {"type": "reasoning", "id": "rs_9", "encrypted_content": "SECRET9",
               "summary": [{"type": "summary_text", "text": "Lire d'abord."}]}
    gpt.replies.append((200, sse(
        {"type": "response.created", "response": {"id": "resp_1", "model": "gpt-x"}},
        {"type": "response.output_item.done", "output_index": 0, "item": thought},
        {"type": "response.reasoning_summary_part.added", "summary_index": 0},
        {"type": "response.reasoning_summary_text.delta", "delta": "Lire "},
        {"type": "response.reasoning_summary_part.added", "summary_index": 1},
        {"type": "response.reasoning_summary_text.delta", "delta": "d'abord."},
        {"type": "response.output_text.delta", "delta": "Je lis é"},
        {"type": "response.output_item.added", "output_index": 2, "item": call},
        {"type": "response.function_call_arguments.delta", "output_index": 2,
         "delta": '{"chemin": '},
        {"type": "response.function_call_arguments.delta", "output_index": 2,
         "delta": '"a.txt"}'},
        {"type": "response.output_item.done", "output_index": 2,
         "item": {**call, "arguments": '{"chemin": "a.txt"}'}},
        {"type": "response.completed", "response": {
            "status": "completed", "output": [],
            "usage": {"input_tokens": 50, "output_tokens": 9}}}), SSE))
    r = asked(gpt, stream_=True, tools=TOOLS, reasoning_effort="low")
    assert r.status_code == 200, r.text
    got = deltas(r.content)
    assert got[0] == {"role": "assistant", "content": ""}
    assert "".join(d.get("reasoning_content", "") for d in got) == "Lire \n\nd'abord."
    assert "".join(d.get("content") or "" for d in got) == "Je lis é"
    calls = [c for d in got for c in d.get("tool_calls") or ()]
    assert (calls[0]["id"], calls[0]["function"]["name"]) == ("call_9", "lire")
    assert "".join(c["function"]["arguments"] for c in calls) == '{"chemin": "a.txt"}'
    docs = [json.loads(line[6:]) for line in r.content.decode().split("\n")
            if line.startswith("data: {")]
    assert [c["finish_reason"] for d in docs for c in d["choices"] if c["finish_reason"]] \
        == ["tool_calls"]
    assert docs[-1]["usage"]["prompt_tokens"] == 50
    assert r.content.endswith(b"data: [DONE]\n\n")
    assert gpt.sent[-1][0] == "/v1/responses", "le catalogue le dit : direct"

    gpt.replies.append((200, sse(
        {"type": "response.created", "response": {"model": "gpt-x"}},
        {"type": "response.output_item.added", "output_index": 0, "item": call},
        {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": '{"ch'},
        {"type": "response.incomplete", "response": {
            "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
            "output": [], "usage": {}}}), SSE))
    r = asked(gpt, stream_=True, tools=TOOLS, messages=[
        {"role": "user", "content": "Lis a.txt"},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_9", "type": "function",
            "function": {"name": "lire", "arguments": '{"chemin": "a.txt"}'}}]},
        {"role": "tool", "tool_call_id": "call_9", "content": "contenu"}])
    assert gpt.sent[-1][1]["input"][1] == thought, "rejouée devant son appel"
    docs = [json.loads(line[6:]) for line in r.content.decode().split("\n")
            if line.startswith("data: {")]
    assert [c["finish_reason"] for d in docs for c in d["choices"] if c["finish_reason"]] \
        == ["length"]

    gpt.replies.append((200, sse(
        {"type": "response.created", "response": {"model": "gpt-x"}},
        {"type": "response.output_text.delta", "delta": "Début"}), SSE))
    r = asked(gpt, stream_=True)
    assert b'"error"' in r.content and r.content.endswith(b"data: [DONE]\n\n")
    assert gpt.lines[-1][4] == 502

    gpt.replies.append((200, sse(
        {"type": "response.created", "response": {"model": "gpt-x"}},
        {"type": "response.failed", "response": {"error": "Panne."}}), SSE))
    r = asked(gpt, stream_=True)
    assert b"Panne." in r.content and r.content.endswith(b"data: [DONE]\n\n")
    assert gpt.lines[-1][4] == 502

    gpt.replies.append((200, json.dumps({"status": "failed", "output": [], "error": {
        "code": "server_error", "message": "Panne."}}).encode(), "application/json"))
    r = asked(gpt)
    assert (r.status_code, r.json()) == (
        502, {"error": {"message": "Panne.", "type": "server_error"}})
    assert gpt.lines[-1][4] == 502

    gpt.replies.append((200, Pieces(b'{"status": "comp', 9, cut=True), "application/json"))
    r = asked(gpt)
    assert (r.status_code, gpt.lines[-1][4]) == (502, 502), "corps JSON coupé"


def test_un_modele_servi_par_chat_y_reste(gpt):
    """Un catalogue multi-protocoles : le modèle que chat/completions sert
    y reste ; celui que seul Responses sert y passe, par son nom comme par
    un alias. Sans effort demandé, il réfléchit à son niveau par défaut :
    résumé et réflexion chiffrée demandés, sans `temperature` ; avec
    l'effort `none`, ni l'un ni l'autre, `temperature` gardée."""
    gpt.catalog = [{"id": "gpt-x", "api": {"chat-completions": {}, "responses": {}}},
                   {"id": "gpt-r", "aliases": ["gpt-r-latest"], "api": {"responses": {}}}]
    for model, path in (("oa/gpt-x", "/v1/chat/completions"), ("oa/gpt-r", "/v1/responses"),
                        ("oa/gpt-r-latest", "/v1/responses")):
        gpt.replies.append((200, chat_doc({"role": "assistant", "content": "ok"}, "stop", 1, 1)
                            if path.endswith("completions") else json.dumps({
                                "status": "completed", "output": [], "usage": {}}).encode(),
                            "application/json"))
        assert asked(gpt, model=model).status_code == 200, model
        assert [p for p, _ in gpt.sent] == [path], model
        if path == "/v1/responses":
            body = gpt.sent[0][1]
            assert (body["reasoning"], body["include"], "temperature" in body) == \
                ({"summary": "auto"}, ["reasoning.encrypted_content"], False), model
        gpt.sent.clear()
    gpt.replies.append((200, json.dumps({"status": "completed", "output": [],
                                         "usage": {}}).encode(), "application/json"))
    asked(gpt, model="oa/gpt-r", reasoning_effort="none")
    assert {k: gpt.sent[0][1].get(k) for k in ("reasoning", "include", "temperature")} == \
        {"reasoning": {"effort": "none"}, "include": None, "temperature": 0.2}


def test_la_boucle_des_outils_heberges_reste_sur_responses(gpt):
    """Un outil hébergé appelé par un modèle que seul Responses sert : le
    tour suivant de la boucle, qui part sans modèle au compte, y passe
    aussi ; en flux, un tour suivant coupé avant sa fin compte la réponse
    502."""
    gpt.catalog = [{"id": "gpt-r", "api": {"responses": {}}}]
    gpt.replies += [
        (200, json.dumps({"status": "completed", "usage": {}, "output": [
            {"type": "function_call", "id": "fc_1", "call_id": "call_w", "name": "web_search",
             "arguments": '{"query": "llama"}'}]}).encode(), "application/json"),
        (200, json.dumps({"status": "completed", "usage": {}, "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "Voilà."}]}]}).encode(),
         "application/json")]
    r = asked(gpt, model="oa/gpt-r", tools=[{"type": "web_search"}])
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "Voilà."
    assert [p for p, _ in gpt.sent] == ["/v1/responses", "/v1/responses"]

    call = {"type": "function_call", "id": "fc_2", "call_id": "call_v", "name": "web_search",
            "arguments": '{"query": "llama"}'}
    gpt.replies += [
        (200, sse({"type": "response.created", "response": {"model": "gpt-r"}},
                  {"type": "response.output_item.added", "output_index": 0, "item": call},
                  {"type": "response.function_call_arguments.delta", "output_index": 0,
                   "delta": call["arguments"]},
                  {"type": "response.completed", "response": {
                      "status": "completed", "output": [call], "usage": {}}}), SSE),
        (200, sse({"type": "response.created", "response": {"model": "gpt-r"}},
                  {"type": "response.output_text.delta", "delta": "Voi"}), SSE)]
    r = asked(gpt, model="oa/gpt-r", stream_=True, tools=[{"type": "web_search"}])
    assert b'"error"' in r.content
    assert gpt.lines[-1][4] == 502
