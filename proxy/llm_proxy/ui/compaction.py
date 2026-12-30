"""
La COMPACTION d'une conversation : la demande de résumé envoyée au modèle,
et les règles qui disent quand la faire. Écrites ici, une fois : la page
les reçoit (/ui/session `chat.compact`, et la route POST /ui/chat/compact
qui fabrique la demande), un tour mené par le proxy les appelle directement.

  request(messages, focus)  la demande de résumé : l'échange, puis la
                            consigne (accolée au dernier message s'il est
                            de l'utilisateur : certains gabarits refusent
                            deux messages de suite du même rôle)
  lighten(messages)         le même échange, allégé : chaque message coupé
                            en son milieu, images et réflexion retirées — la seconde
                            demande, quand le contexte déborde déjà
  too_long(message)         une erreur du backend dit-elle « contexte trop
                            long » ?
  settings()                AUTO_AT, CHARS_PER_TOKEN, IMAGE_TOKENS et le
                            motif de too_long, pour la page

Le résumé lui-même est un message `role: "summary"` de la conversation ;
chat_history.messages le met au prompt système
à la place de ce qui le précède.
"""

import re

from .. import prompts

AUTO_AT = 0.8                 # le résumé automatique : à cette part du contexte
CHARS_PER_TOKEN = 3.5         # une estimation, en français comme en code
IMAGE_TOKENS = 1000           # une image jointe, à peu près
# Une erreur de backend qui dit le contexte dépassé (llama.cpp, vLLM, OpenAI,
# Anthropic, Mistral…). Écrit pour Python et pour JavaScript à la fois.
TOO_LONG = (r"context.{0,40}(length|window|size|limit)|contexte|too long|too many tokens"
            r"|maximum.*(length|tokens)|exceeds?.*(context|tokens)")
_TOO_LONG = re.compile(TOO_LONG, re.IGNORECASE)
# Ce que garde lighten d'un message, par rôle (caractères).
LIGHT = {"tool": 600, "system": 6000}
LIGHT_OTHER = 2500


def too_long(message: str) -> bool:
    return bool(_TOO_LONG.search(message or ""))


def request(messages: list[dict], focus: str = "") -> list[dict]:
    ask = prompts.text("compact.instruction")
    focus = focus.strip()
    if focus:
        ask += "\n\n" + prompts.text("compact.focus", focus=focus)
    out = list(messages)
    last = out[-1] if out else None
    if last and last.get("role") == "user" and isinstance(last.get("content"), str):
        out[-1] = {**last, "content": last["content"] + "\n\n---\n\n" + ask}
    else:
        out.append({"role": "user", "content": ask})
    return out


def _clip_middle(text: str, keep: int) -> str:
    """Le début (60 %) et la fin (40 %) d'un long texte."""
    if len(text) <= keep:
        return text
    head, tail = -(-keep * 6 // 10), keep * 4 // 10
    return (text[:head] + "\n" + prompts.text("compact.clipped", count=len(text) - keep)
            + "\n" + text[len(text) - tail:])


def lighten(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            content = "\n".join(str(p.get("text") or "") for p in content
                                if isinstance(p, dict) and p.get("type") == "text") \
                + " " + prompts.text("compact.image_removed")
        if isinstance(content, str):
            content = _clip_middle(content, LIGHT.get(m["role"], LIGHT_OTHER))
        out.append({**{k: v for k, v in m.items() if k != "reasoning_content"},
                    "content": content})
    return out


def settings() -> dict:
    """Ce que la page en lit (/ui/session, `chat.compact`)."""
    return {"auto_at": AUTO_AT, "chars_per_token": CHARS_PER_TOKEN,
            "image_tokens": IMAGE_TOKENS, "too_long": TOO_LONG}
