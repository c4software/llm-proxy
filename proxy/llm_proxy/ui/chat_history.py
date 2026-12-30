"""
L'HISTORIQUE d'une conversation de la page, tel que le modèle le reçoit,
construit par le PROXY seul : pour la page (le corps `x_history` de
/ui/chat/completions, /ui/chat/system, /ui/chat/compact) comme pour un
tour qu'il mène lui-même dans une conversation existante (un rappel,
ui/reminder_turn.py). Les cas de tests/chat_history_cases.json le
décrivent.

  messages(owner, doc, upto, …)  → les messages jusqu'à `upto` (exclu)
  from_page(owner, history)      → ceux que la page demande : sa
                                   conversation, `upto`, les consignes de
                                   ses outils ; et les tours d'outils de
                                   la réponse en cours (msgs[upto])
  system_prompt(doc, upto, g)    → le prompt système seul
  options(doc)                   → ses réglages de requête : température,
                                   réflexion

Un tour qui a appelé des outils de la page (`steps`) :
  - pour la page (`calls`), rejoué tel quel : réflexion, appels
    (`tool_calls`), résultats (`tool`), images rendues ;
  - pour un tour du proxy, APLATI en texte (prompts reminder.page_step,
    reminder.page_call) : ces outils ne sont pas déclarés ici, et un
    historique `tool_calls` sans `tools` déclarés est refusé par certains
    backends (Anthropic).
Les images du compte (/ui/assets/<id>) sont lues dans la base du compte
(conversations.asset), jamais par une requête ; `images` faux (modèle
sans vision) : elles ne partent pas.
BLOQUANT (la base, pour les images).
"""

import base64
import math

from .. import prompts
from ..storage import conversations

MAX_CALL_CHARS = 2000         # le résultat d'un appel d'outil de la page aplati, au plus


def _summary_done(m: dict) -> bool:
    return m.get("role") == "summary" and not m.get("running") and not m.get("error") \
        and bool((m.get("content") or "").strip())


def start(doc: dict, upto: int) -> int:
    """compact.js start : le premier message envoyé, après le dernier
    résumé réussi."""
    msgs = doc.get("messages") or []
    for i in range(min(upto, len(msgs)) - 1, -1, -1):
        if _summary_done(msgs[i]):
            return i + 1
    return 0


def _image_url(owner: str, url) -> str | None:
    """Une image jointe : une URL data: telle quelle, une image du compte
    lue dans sa base ; rien d'autre (aucune requête vers une adresse du
    document)."""
    if not isinstance(url, str):
        return None
    if url.startswith("data:image/"):
        return url
    if url.startswith(conversations.ASSET_PATH):
        hit = conversations.asset(owner, url[len(conversations.ASSET_PATH):])
        if hit is not None and str(hit[0]).startswith("image/"):
            return f"data:{hit[0]};base64," + base64.b64encode(hit[2]).decode()
    return None


def content(owner: str, m: dict, state: str = "", images: bool = True):
    """Un message de l'utilisateur : texte seul, ou parties (texte,
    images). Un fichier joint que le message ne porte pas (`file` : tableur,
    PDF, texte long) : son nom et sa taille. Un réveil (`wakeup`, envoyé par
    la page), un rappel (`reminder`) et un tour de tâche longue (`task`),
    menés par le proxy, sont marqués comme tels."""
    attachments = m.get("attachments") or []
    if m.get("wakeup"):
        text = prompts.text("messages.wakeup", reason=m["wakeup"].get("reason") or "",
                            prompt=m.get("content") or "")
    elif m.get("reminder"):
        text = prompts.text("messages.reminder", name=m["reminder"].get("name") or "",
                            when=m["reminder"].get("when") or "", prompt=m.get("content") or "")
    elif m.get("task"):
        text = prompts.text("messages.task", round=m["task"].get("round") or "",
                            left=m["task"].get("left") or "", prompt=m.get("content") or "")
    else:
        text = m.get("content") or ""
    for f in attachments:
        name = str(f.get("name") or "").replace('"', "'")
        if f.get("kind") == "text":
            text += f'\n\n<file name="{name}">\n{f.get("data") or ""}\n</file>'
        elif f.get("kind") == "file":
            size = f.get("size")
            text += "\n\n" + prompts.text("messages.file", name=name,
                                          size=str(size) if isinstance(size, int) else "?")
    if state:
        text += "\n\n" + prompts.text("messages.state", state=state)
    urls = [u for a in attachments if a.get("kind") == "image" and a.get("data") and images
            if (u := _image_url(owner, a["data"]))]
    if not urls:
        return text
    return ([{"type": "text", "text": text}] if text else []) \
        + [{"type": "image_url", "image_url": {"url": u}} for u in urls]


def _thoughts(m: dict) -> list[str]:
    """La réflexion d'une réponse aux outils de la page, tour par tour, puis
    celle de son dernier texte. `reasoningEnd` compte comme la page (unités
    UTF-16) ; une réponse d'avant ces positions n'en rend aucune."""
    steps = m.get("steps") or []
    raw = (m.get("reasoning") or "").encode("utf-16-le", "surrogatepass")
    ends = [s.get("reasoningEnd") for s in steps]
    if not all(isinstance(e, int) and not isinstance(e, bool) for e in ends) \
            or ends != sorted(ends) or (ends and not 0 <= ends[0] <= ends[-1] <= len(raw) // 2):
        return [""] * (len(steps) + 1)
    return [raw[a * 2:b * 2].decode("utf-16-le", "replace")
            for a, b in zip([0, *ends], [*ends, len(raw) // 2])]


def _thinking(msg: dict, thought: str) -> dict:
    """relaying.fit_fields retire ce champ vers une API stricte."""
    return {**msg, "reasoning_content": thought} if thought else msg


def _steps(owner: str, m: dict, images: bool) -> list[dict]:
    """Les tours d'outils de la page, rejoués tels qu'ils ont été vus :
    chaque étape, un message assistant à `tool_calls` puis un message
    `tool` par appel ; une image rendue par un outil suit, dans un message
    de l'utilisateur (tous les backends le lisent)."""
    out: list[dict] = []
    for step, thought in zip(m.get("steps") or [], _thoughts(m)):
        calls = step.get("calls") or []
        out.append(_thinking(
            {"role": "assistant", "content": step.get("content") or None,
             "tool_calls": [{"id": c.get("id"), "type": "function", "function": {
                 "name": c.get("name"), "arguments": c.get("arguments") or "{}"}}
                 for c in calls]}, thought))
        out += [{"role": "tool", "tool_call_id": c.get("id"), "content": c.get("result")}
                for c in calls]
        shown = [(c, u) for c in calls if images and (u := _image_url(owner, c.get("image")))]
        if shown:
            out.append({"role": "user", "content": [
                {"type": "text", "text": prompts.text(
                    "messages.tool_images",
                    names=", ".join(str(c.get("name") or "") for c, _ in shown))},
                *({"type": "image_url", "image_url": {"url": u}} for _, u in shown)]})
    return out


def _flatten(m: dict) -> str:
    """Un tour aux outils de la page, en texte : ses textes, ses appels et
    leurs résultats (coupés), son dernier texte."""
    parts = []
    for step in m.get("steps") or []:
        if step.get("content"):
            parts.append(step["content"])
        calls = "\n".join(prompts.text(
            "reminder.page_call", name=c.get("name") or "", arguments=c.get("arguments") or "{}",
            result=str(c.get("result") or "")[:MAX_CALL_CHARS]) for c in step.get("calls") or [])
        parts.append(prompts.text("reminder.page_step", calls=calls))
    if m.get("final"):
        parts.append(m["final"])
    return "\n\n".join(parts)


def system_prompt(doc: dict, upto: int, guidance: str = "") -> str:
    """Le prompt système : celui de la conversation, puis — après un
    RÉSUMÉ — lui, puis `guidance` (les consignes des outils de la page)."""
    msgs = doc.get("messages") or []
    first = start(doc, upto)
    summary = prompts.text("compact.preamble", summary=msgs[first - 1]["content"].strip()) \
        if first else ""
    return "\n\n".join(x for x in ((doc.get("system") or "").strip(), summary, guidance) if x)


def messages(owner: str, doc: dict, upto: int, images: bool = True,
             guidance: str = "", calls: bool = False) -> list[dict]:
    """Le prompt système (system_prompt), puis l'échange à partir du dernier
    résumé. `calls` : les tours d'outils de la page rejoués en appels,
    sinon aplatis."""
    msgs = doc.get("messages") or []
    first = start(doc, upto)
    system = system_prompt(doc, upto, guidance)
    out: list[dict] = [{"role": "system", "content": system}] if system else []
    shown = ""
    for m in msgs[first:upto]:
        role = m.get("role")
        if role == "summary":
            continue
        if role == "user":
            now = m["state"] if isinstance(m.get("state"), str) else shown
            joined = "" if now == shown else now or prompts.text("messages.nothing")
            shown = now
            out.append({"role": "user", "content": content(owner, m, joined, images)})
        # Une réponse en erreur ou vide n'est pas renvoyée : le modèle ne
        # l'a jamais écrite.
        elif m.get("steps") and calls:
            out += _steps(owner, m, images)
            if m.get("final"):
                out.append(_thinking({"role": "assistant", "content": m["final"]},
                                     _thoughts(m)[-1]))
        elif m.get("steps"):
            out.append({"role": "assistant", "content": _flatten(m)})
        elif m.get("content"):
            out.append({"role": "assistant", "content": m["content"]})
        elif m.get("attachments"):
            out.append({"role": "assistant", "content": prompts.text(
                "messages.generated_image",
                names=", ".join(str(a.get("name") or "") for a in m["attachments"]))})
    return out


class Unreadable(ValueError):
    """Un historique de la page mal formé."""


_TEXT = (str, type(None))


def _well_formed(m: dict) -> bool:
    """Un message de la page tel que messages() le lit : textes en texte,
    listes d'objets là où il en faut."""
    def objects(value) -> bool:
        return value is None or (isinstance(value, list)
                                 and all(isinstance(x, dict) for x in value))
    steps = m.get("steps")
    return all(isinstance(m.get(k), _TEXT) for k in ("role", "content", "state", "final", "reasoning")) \
        and all(isinstance(m.get(k), (dict, type(None))) for k in ("wakeup", "reminder", "task")) \
        and objects(m.get("attachments")) and objects(steps) \
        and all(isinstance(s.get("content"), _TEXT) and objects(s.get("calls"))
                and all(isinstance(c.get(k), _TEXT) for c in s.get("calls") or []
                        for k in ("id", "name", "arguments", "result", "image"))
                for s in steps or [])


def read(history) -> tuple[dict, int, str]:
    """`history`, l'échange que la page envoie : {"conversation":
    {"system", "temperature", "reasoning", "messages"}, "upto",
    "guidance"} → (conversation, upto, guidance), ou Unreadable."""
    if not isinstance(history, dict):
        raise Unreadable("historique attendu : {\"conversation\", \"upto\", \"guidance\"}")
    doc, upto, guidance = history.get("conversation"), history.get("upto"), \
        history.get("guidance", "")
    msgs = doc.get("messages") if isinstance(doc, dict) else None
    if not isinstance(msgs, list) or not all(isinstance(m, dict) and _well_formed(m)
                                             for m in msgs) \
            or not isinstance(doc.get("system"), _TEXT) \
            or not isinstance(upto, int) or isinstance(upto, bool) \
            or not 0 <= upto <= len(msgs) or not isinstance(guidance, str):
        raise Unreadable("historique mal formé : conversation.messages (objets aux "
                         "champs texte ou listes d'objets), upto (entier, au plus leur "
                         "nombre), guidance (texte)")
    return doc, upto, guidance


def system_from_page(owner: str, history) -> str:
    """Le prompt système de la conversation que la page envoie (read)."""
    return system_prompt(*read(history))


def from_page(owner: str, history) -> list[dict]:
    """L'échange que la page envoie (read) — sa conversation, même jamais
    gardée (incognito) — en messages : jusqu'à `upto` (exclu), puis les
    tours d'outils déjà faits de la réponse en cours (`upto`), rejoués en
    appels."""
    doc, upto, guidance = read(history)
    out = messages(owner, doc, upto, True, guidance, calls=True)
    live = doc["messages"][upto] if upto < len(doc["messages"]) else {}
    if live.get("role") == "assistant":
        out += _steps(owner, live, True)
    return out


def options(doc: dict) -> dict:
    """La température (un nombre fini, celui que la page enregistre ;
    sinon rien) et le niveau de réflexion de la conversation.
    `reasoning_effort` est compris de llama.cpp (il ACTIVE la réflexion
    d'un Qwen3, éteinte par défaut) et de vLLM (gpt-oss : courte ou
    longue) ; « none » coupe celle d'un modèle hybride par son gabarit
    (enable_thinking) — gpt-oss, lui, réfléchit toujours un peu. « auto » :
    rien."""
    out: dict = {}
    t = doc.get("temperature")
    if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t):
        out["temperature"] = t
    effort = doc.get("reasoning") or "auto"
    if effort in ("low", "medium", "high"):
        out["reasoning_effort"] = effort
    elif effort == "none":
        out["chat_template_kwargs"] = {"enable_thinking": False}
    return out
