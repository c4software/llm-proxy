"""L'échange d'une conversation de la page tel que le modèle le reçoit,
construit par le proxy (ui/chat_history.py) : pour la page (`x_history`,
rejoué avec ses appels d'outils) comme pour un tour qu'il mène lui-même
(un rappel, aplati). Les cas de tests/chat_history_cases.json ; les
images lues dans la base du seul compte. Aucun réseau."""

import json
from pathlib import Path

import pytest

from llm_proxy import prompts
from llm_proxy.core.identity import owner as digest
from llm_proxy.storage import conversations
from llm_proxy.ui import chat_history

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
CASES = json.loads((Path(__file__).parent / "chat_history_cases.json").read_text())
A, B = digest("sk-a"), digest("sk-b")


@pytest.fixture(autouse=True)
def base(monkeypatch, tmp_path):
    monkeypatch.setattr(conversations, "DB_PATH", str(tmp_path / "conversations.db"))


def page(messages, upto=None, guidance="", **conv) -> dict:
    """L'échange tel que la page l'envoie (api.js history)."""
    return {"conversation": {"system": "", **conv, "messages": messages},
            "upto": len(messages) if upto is None else upto, "guidance": guidance}


# ── les messages ────────────────────────────────────────────────────────

def test_les_cas_de_l_historique():
    """Prompt système, état joint quand il change, réponse en erreur non
    rejouée, pièces jointes, fichier joint sans ses octets, résumé, réveil,
    rappel, image générée."""
    for c in CASES["cases"]:
        assert chat_history.messages(A, c["conv"], c["upto"]) == c["expected"], c["name"]


def test_ajout_seul_un_tour_de_plus_ne_change_rien_a_ce_qui_precede():
    msgs = [{"role": "user", "content": "un", "state": "artifact A"},
            {"role": "assistant", "content": "r1"},
            {"role": "user", "content": "deux", "state": "artifact A"},
            {"role": "assistant", "content": "", "error": "boom"},
            {"role": "user", "content": "trois", "state": "artifact B"},
            {"role": "assistant", "content": "r3"}]
    before = chat_history.from_page(A, page(msgs, 3, "consignes", system="Sois bref."))
    after = chat_history.from_page(A, page(msgs, 5, "consignes", system="Sois bref."))
    assert after[:len(before)] == before
    assert after[0]["content"] == "Sois bref.\n\nconsignes"
    assert after[3]["content"] == "deux", "l'état n'est joint que quand il change"
    assert after[4]["content"].endswith(prompts.text("messages.state", state="artifact B"))


def test_la_page_rejoue_ses_tours_d_outils_en_appels():
    """Pour la page, un tour à ses outils repart tel qu'il a été vu :
    appels, résultats entiers, images rendues ; puis les tours déjà faits
    de la réponse en cours. Seules les images du compte sont lues."""
    mine = conversations.add_asset(A, "c" * 16, "a.png", PNG)["url"]
    theirs = conversations.add_asset(B, "d" * 16, "b.png", PNG)["url"]
    call = lambda i, image: {"id": i, "name": "run_js", "arguments": "{}",
                             "result": "x" * 5000, "image": image}
    msgs = [{"role": "user", "content": "vas-y"},
            {"role": "assistant", "content": "…", "final": "Fini.",
             "steps": [{"content": "Je lance.", "calls": [call("c1", mine), call("c2", theirs)]}]},
            {"role": "user", "content": "encore"},
            {"role": "assistant", "content": "", "steps": [{"content": "", "calls": [call("c3", "")]}]}]
    out = chat_history.from_page(A, page(msgs, 3))
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "tool", "user", "assistant",
                                        "user", "assistant", "tool"]
    assert out[1] == {"role": "assistant", "content": "Je lance.", "tool_calls": [
        {"id": c, "type": "function", "function": {"name": "run_js", "arguments": "{}"}}
        for c in ("c1", "c2")]}
    assert out[2] == {"role": "tool", "tool_call_id": "c1", "content": "x" * 5000}
    images = [p for p in out[4]["content"] if p["type"] == "image_url"]
    assert len(images) == 1 and images[0]["image_url"]["url"].startswith("data:image/png;base64,"), \
        "pas l'image d'un autre compte"
    assert out[5] == {"role": "assistant", "content": "Fini."}
    assert out[7]["tool_calls"][0]["id"] == "c3" and out[7]["content"] is None, "la réponse en cours"


def test_la_reflexion_d_une_reponse_a_outils_suit_ses_tours():
    """Coupée aux positions de la page (unités UTF-16 : un émoji en vaut
    deux) ; des positions absentes ou fausses n'en rendent aucune."""
    call = {"id": "c", "name": "run_js", "arguments": "{}", "result": "ok"}

    def thoughts(reasoning, *ends, **extra):
        msgs = [{"role": "user", "content": "x"},
                {"role": "assistant", "content": "…", "final": "Fini.", "reasoning": reasoning,
                 "steps": [{"content": "", "calls": [call],
                            **({} if e is None else {"reasoningEnd": e})} for e in ends]},
                {"role": "user", "content": "y"}]
        done = chat_history.from_page(A, page(msgs))
        live = chat_history.from_page(A, page(msgs, 1))      # la réponse en cours
        found = [m.get("reasoning_content") for m in done if m["role"] == "assistant"]
        assert [m.get("reasoning_content") for m in live if m["role"] == "assistant"] == found[:-1]
        return found

    assert thoughts("🦉A\nBC", 4, 5) == ["🦉A\n", "B", "C"]
    assert thoughts("AB", 1, 1) == ["A", None, "B"]
    for wrong in ((None, 1), (2, 1), (1, 9), (-1, 1), (True, 1)):
        assert thoughts("AB", *wrong) == [None, None, None], wrong
    # Un tour mené par le proxy l'aplatit en texte : sans elle.
    doc = {"messages": [{"role": "assistant", "content": "…", "reasoning": "A",
                         "steps": [{"content": "", "calls": [call], "reasoningEnd": 1}]}]}
    assert "reasoning_content" not in chat_history.messages(A, doc, 1)[0]


def test_un_tour_du_proxy_aplatit_les_outils_de_la_page_et_lit_les_images_du_compte():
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


def test_un_historique_de_la_page_mal_forme_est_refuse():
    for bad in (None, "x", {"conversation": {"messages": "x"}, "upto": 0},
                page(["x"], 0), page([], 1), page([], True), page([], 0, guidance=3),
                page([], system=3),
                page([{"role": "user", "wakeup": "pas un objet"}]),
                page([{"role": "user", "content": ["a"], "state": "s"}]),
                page([{"role": "user", "content": 123}]),
                page([{"role": "assistant", "final": {}}]),
                page([{"role": "user", "attachments": "x"}]),
                page([{"role": "assistant", "steps": "x"}]),
                page([{"role": "assistant", "steps": [{"calls": "x"}]}]),
                page([{"role": "assistant", "steps": [{"content": 1, "calls": []}]}]),
                page([{"role": "assistant", "steps": [{"calls": [{"result": ["x"]}]}]}]),
                page([{"role": "assistant", "steps": [{"calls": [{"arguments": {}}]}]}]),
                page([{"role": [], "content": "x"}])):
        try:
            chat_history.from_page(A, bad)
        except chat_history.Unreadable:
            continue
        pytest.fail(f"accepté : {bad!r}")


# ── les réglages ────────────────────────────────────────────────────────

def test_reglages_de_requete_tires_de_la_conversation():
    """La température (un nombre fini), le niveau de réflexion."""
    for c in CASES["options"]:
        assert chat_history.options(c["conv"]) == c["expected"], c["name"]
    # Hors JSON : un nombre non fini n'est pas une température.
    for bad in (float("inf"), float("-inf"), float("nan")):
        assert chat_history.options({"temperature": bad}) == {}, bad
