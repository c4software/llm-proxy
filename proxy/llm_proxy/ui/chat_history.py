"""
L'HISTORIQUE d'une conversation de la page, tel que le modèle le reçoit,
construit par le PROXY : pour un tour qu'il mène lui-même dans une
conversation existante (un rappel, ui/reminder_turn.py). Le double de la
page — web/static/chat/api.js (apiMessages, apiContent) et compact.js
(start, preamble) — : mêmes règles, mêmes prompts (domaine `chat`), et
les cas partagés de tests/chat_history_cases.json, vérifiés des deux côtés.

  messages(owner, doc, upto, images) → les messages jusqu'à `upto` (exclu)

Ce qui diffère de la page, parce que le proxy n'a pas le navigateur :
  - pas de consignes des outils de la page au prompt système ;
  - un tour qui a appelé des outils de la page (`steps`) est APLATI en
    texte (prompts reminder.page_step, reminder.page_call) : ces outils ne
    sont pas déclarés ici, et un historique `tool_calls` sans `tools`
    déclarés est refusé par certains backends (Anthropic) ;
  - les images du compte (/ui/assets/<id>) sont lues dans la base du
    compte (conversations.asset), jamais par une requête ; `images` faux
    (modèle sans vision) : elles ne partent pas.
BLOQUANT (la base, pour les images).
"""

import base64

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
    """api.js apiContent : texte seul, ou parties (texte, images)."""
    attachments = m.get("attachments") or []
    if m.get("wakeup"):
        text = prompts.text("messages.wakeup", reason=m["wakeup"].get("reason") or "",
                            prompt=m.get("content") or "")
    elif m.get("reminder"):
        text = prompts.text("messages.reminder", name=m["reminder"].get("name") or "",
                            when=m["reminder"].get("when") or "", prompt=m.get("content") or "")
    else:
        text = m.get("content") or ""
    for f in attachments:
        if f.get("kind") == "text":
            name = str(f.get("name") or "").replace('"', "'")
            text += f'\n\n<file name="{name}">\n{f.get("data") or ""}\n</file>'
    if state:
        text += "\n\n" + prompts.text("messages.state", state=state)
    urls = [u for a in attachments if a.get("kind") == "image" and a.get("data") and images
            if (u := _image_url(owner, a["data"]))]
    if not urls:
        return text
    return ([{"type": "text", "text": text}] if text else []) \
        + [{"type": "image_url", "image_url": {"url": u}} for u in urls]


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


def messages(owner: str, doc: dict, upto: int, images: bool = True) -> list[dict]:
    """api.js apiMessages, sans consignes des outils de la page."""
    msgs = doc.get("messages") or []
    first = start(doc, upto)
    summary = prompts.text("compact.preamble", summary=msgs[first - 1]["content"].strip()) \
        if first else ""
    system = "\n\n".join(x for x in ((doc.get("system") or "").strip(), summary) if x)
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
        elif m.get("steps"):
            out.append({"role": "assistant", "content": _flatten(m)})
        elif m.get("content"):
            out.append({"role": "assistant", "content": m["content"]})
        elif m.get("attachments"):
            out.append({"role": "assistant", "content": prompts.text(
                "messages.generated_image",
                names=", ".join(str(a.get("name") or "") for a in m["attachments"]))})
    return out
