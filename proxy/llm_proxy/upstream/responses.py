"""
L'API RESPONSES d'OpenAI (POST /v1/responses) derrière un backend
`api = "openai"`, pour les modèles que chat/completions ne sert pas en
entier : le reste du proxy continue de parler chat/completions.

Un modèle y passe de lui-même (relaying.send_upstream), sans réglage :
  * son catalogue dit qu'il n'est servi que par Responses (champ `api`
    d'un catalogue multi-protocoles : OpenCode Zen) ;
  * ou l'amont refuse une requête chat/completions en renvoyant vers
    /v1/responses (GPT-6 : outils et `reasoning_effort` ensemble) : la
    requête est rejouée aussitôt par Responses, et le modèle retenu
    (Backend.responses_models) jusqu'au redémarrage.

L'adaptateur se tient au seul point de sortie, comme upstream/anthropic.py :
  * la requête chat/completions est traduite en requête Responses, SANS
    ÉTAT (`store: false`) : l'historique entier part à chaque tour ;
  * la réponse (JSON, ou flux SSE) est retraduite en chat/completions.

Ce que la traduction ajoute :
  * `reasoning_effort` → `reasoning.effort`, avec le RÉSUMÉ de la réflexion
    demandé (`summary: "auto"`), rendu en `reasoning_content` ;
  * la réflexion CHIFFRÉE (`include: reasoning.encrypted_content`) des tours
    qui appellent des outils, gardée en mémoire et rejouée devant ces
    appels quand le client renvoie l'historique (il ne la garde pas) ;
  * l'usage : tokens lus du cache (`cached_tokens`) et de réflexion.

Retirés : `stop`, `n`, `logprobs`, `seed`, `user` (sans équivalent), et
`temperature` / `top_p` quand une réflexion est demandée (les modèles à
réflexion les refusent).
"""

import copy
import json
import time
import uuid
from collections import OrderedDict

from ..core import efforts
from ..core.settings import log
from .openai import Adapted

PATH = "/v1/responses"

# Les mots d'un refus de chat/completions qui renvoie vers Responses
# (« … use /v1/responses or set reasoning_effort to 'none' »).
REDIRECT = "/v1/responses"

FINISH = {"max_output_tokens": "length", "content_filter": "content_filter"}

# Ce que Responses accepte comme niveau de réflexion.
_EFFORTS = {"none": "none", "off": "none", "minimal": "minimal", "low": "low",
            "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}


def wants_responses(status: int, body: bytes) -> bool:
    """Un refus de chat/completions qui renvoie vers /v1/responses ?"""
    return status == 400 and REDIRECT.encode() in body


def only_responses(api) -> bool:
    """Le champ `api` d'un modèle de catalogue multi-protocoles : servi par
    Responses et pas par chat/completions ?"""
    return isinstance(api, dict) and "responses" in api and "chat-completions" not in api


# ── la réflexion à rejouer ──────────────────────────────────────────────
# Les éléments `reasoning` (chiffrés) d'un tour qui appelle des outils,
# indexés par l'id de son premier appel. Mémoire bornée, perdue au
# redémarrage : la requête passe alors sans cette réflexion.
_TURNS: "OrderedDict[str, list]" = OrderedDict()
_TURNS_MAX = 4096


def _remember(items: list) -> None:
    calls = [i for i in items if isinstance(i, dict) and i.get("type") == "function_call"
             and i.get("call_id")]
    thoughts = [{"type": "reasoning", "id": i.get("id"),
                 "summary": i["summary"] if isinstance(i.get("summary"), list) else [],
                 "encrypted_content": i["encrypted_content"]}
                for i in items if isinstance(i, dict) and i.get("type") == "reasoning"
                and i.get("encrypted_content")]
    if not calls or not thoughts:
        return
    key = calls[0]["call_id"]
    _TURNS[key] = thoughts
    _TURNS.move_to_end(key)
    while len(_TURNS) > _TURNS_MAX:
        _TURNS.popitem(last=False)


# ── requête : chat/completions → Responses ──────────────────────────────

def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in content if isinstance(p, dict)
                     and p.get("type") == "text" and isinstance(p.get("text"), str)) \
        if isinstance(content, list) else ""


def _user_content(content):
    """Le contenu d'un message utilisateur : une chaîne, ou ses parties
    (`input_text`, `input_image`)."""
    if not isinstance(content, list):
        return _text(content)
    parts = []
    for p in content:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text" and isinstance(p.get("text"), str):
            parts.append({"type": "input_text", "text": p["text"]})
        elif p.get("type") == "image_url":
            url = p.get("image_url")
            url = url.get("url") if isinstance(url, dict) else url
            if isinstance(url, str) and url:
                parts.append({"type": "input_image", "image_url": url})
    return parts


def _input(chat: list) -> tuple[str, list]:
    """(instructions, input) : les messages système et développeur en
    instructions, le reste en éléments ; un tour d'appels d'outils précédé
    de sa réflexion connue."""
    system, items = [], []
    for msg in chat:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role in ("system", "developer"):
            if (t := _text(msg.get("content"))).strip():
                system.append(t)
        elif role == "assistant":
            calls = [c for c in msg.get("tool_calls") or [] if isinstance(c, dict)]
            if calls:
                items += copy.deepcopy(_TURNS.get(str(calls[0].get("id") or ""), []))
            if (t := _text(msg.get("content"))).strip():
                items.append({"role": "assistant", "content": t})
            for c in calls:
                fn = c.get("function") or {}
                items.append({"type": "function_call", "call_id": str(c.get("id") or ""),
                              "name": str(fn.get("name") or ""),
                              "arguments": str(fn.get("arguments") or "{}")})
        elif role in ("tool", "function"):
            items.append({"type": "function_call_output",
                          "call_id": str(msg.get("tool_call_id") or ""),
                          "output": _text(msg.get("content")) or "(vide)"})
        else:
            content = _user_content(msg.get("content"))
            if content:
                items.append({"role": "user", "content": content})
    return "\n\n".join(system), items


def _tool_choice(choice):
    if choice in ("auto", "none", "required"):
        return choice
    if isinstance(choice, dict):
        fn = choice.get("function")
        name = (fn.get("name") if isinstance(fn, dict) else None) or choice.get("name")
        if name:
            return {"type": "function", "name": str(name)}
    return None


def _format(fmt) -> dict | None:
    if not isinstance(fmt, dict):
        return None
    if fmt.get("type") == "json_object":
        return {"type": "json_object"}
    if fmt.get("type") == "json_schema" and isinstance(fmt.get("json_schema"), dict):
        js = fmt["json_schema"]
        out = {"type": "json_schema", "name": str(js.get("name") or "reponse"),
               "schema": js.get("schema") if isinstance(js.get("schema"), dict) else {}}
        if isinstance(js.get("strict"), bool):
            out["strict"] = js["strict"]
        return out
    return None


def to_responses(payload: dict) -> dict:
    """La requête Responses d'une requête chat/completions (modèle déjà
    sans préfixe)."""
    instructions, items = _input(payload.get("messages") or [])
    body = {"model": payload.get("model"), "input": items, "store": False}
    if instructions:
        body["instructions"] = instructions
    if payload.get("stream"):
        body["stream"] = True
    limit = payload.get("max_completion_tokens") or payload.get("max_tokens")
    if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
        body["max_output_tokens"] = limit
    tools = []
    for t in payload.get("tools") or []:
        fn = t.get("function") if isinstance(t, dict) else None
        if isinstance(fn, dict) and fn.get("name"):
            # `strict` vaut vrai par défaut dans Responses, faux dans
            # chat/completions : un schéma ordinaire serait refusé.
            tools.append({"type": "function", "name": fn["name"],
                          "description": str(fn.get("description") or ""),
                          "parameters": fn.get("parameters")
                          if isinstance(fn.get("parameters"), dict)
                          else {"type": "object", "properties": {}},
                          "strict": fn.get("strict") is True})
    if tools:
        body["tools"] = tools
        if (choice := _tool_choice(payload.get("tool_choice"))) is not None:
            body["tool_choice"] = choice
        if isinstance(payload.get("parallel_tool_calls"), bool):
            body["parallel_tool_calls"] = payload["parallel_tool_calls"]
    effort = _EFFORTS.get(str(payload.get("reasoning_effort") or "").lower()
                          or efforts.template_effort(payload.get("chat_template_kwargs")))
    if effort:
        body["reasoning"] = {"effort": effort}
        if effort != "none":
            body["reasoning"]["summary"] = "auto"
            body["include"] = ["reasoning.encrypted_content"]
    if not effort or effort == "none":
        for k in ("temperature", "top_p"):
            if isinstance(payload.get(k), (int, float)) and not isinstance(payload.get(k), bool):
                body[k] = payload[k]
    if (fmt := _format(payload.get("response_format"))) is not None:
        body["text"] = {"format": fmt}
    for k in ("prompt_cache_key", "service_tier", "metadata"):
        if payload.get(k) is not None:
            body[k] = payload[k]
    return body


# ── réponse : Responses → chat/completions ──────────────────────────────

def _usage(u) -> dict:
    u = u if isinstance(u, dict) else {}
    prompt = int(u.get("input_tokens") or 0)
    completion = int(u.get("output_tokens") or 0)
    cached = int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    reasoning = int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "prompt_tokens_details": {"cached_tokens": cached},
            "completion_tokens_details": {"reasoning_tokens": reasoning}}


def _finish(resp: dict, calls: bool) -> str:
    """Coupée (sortie bornée, filtre) : dit avant les appels, dont les
    arguments seraient tronqués."""
    if resp.get("status") == "incomplete":
        return FINISH.get((resp.get("incomplete_details") or {}).get("reason"), "length")
    return "tool_calls" if calls else "stop"


def _summary(item: dict) -> str:
    return "\n\n".join(str(s.get("text") or "") for s in item.get("summary") or []
                       if isinstance(s, dict) and s.get("text"))


def from_response(resp: dict) -> dict:
    """Une réponse Responses complète → chat.completion."""
    text, reasoning, calls = [], [], []
    for item in resp.get("output") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "output_text":
                    text.append(str(part.get("text") or ""))
                elif isinstance(part, dict) and part.get("type") == "refusal":
                    text.append(str(part.get("refusal") or ""))
        elif kind == "reasoning":
            if s := _summary(item):
                reasoning.append(s)
        elif kind == "function_call":
            calls.append({"id": item.get("call_id"), "type": "function",
                          "function": {"name": item.get("name"),
                                       "arguments": item.get("arguments") or "{}"}})
    _remember(list(resp.get("output") or []))
    message = {"role": "assistant", "content": "".join(text) or None}
    if reasoning:
        message["reasoning_content"] = "\n\n".join(reasoning)
    if calls:
        message["tool_calls"] = calls
    return {"id": resp.get("id") or "chatcmpl-" + uuid.uuid4().hex,
            "object": "chat.completion",
            "created": int(resp.get("created_at") or time.time()),
            "model": resp.get("model"),
            "choices": [{"index": 0, "message": message,
                         "finish_reason": _finish(resp, bool(calls))}],
            "usage": _usage(resp.get("usage"))}


def _chunk(base: dict, delta: dict, finish=None, usage=None) -> bytes:
    doc = {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        doc["choices"] = []
        doc["usage"] = usage
    return b"data: " + json.dumps(doc, ensure_ascii=False).encode() + b"\n\n"


def _error_chunk(message: str, kind: str) -> bytes:
    return (b"data: " + json.dumps({"error": {"message": message, "type": kind}},
                                   ensure_ascii=False).encode()
            + b"\n\n" + b"data: [DONE]\n\n")


class StreamTranslator:
    """Le flux SSE de Responses → le flux chat.completion.chunk."""

    def __init__(self):
        self._buf = b""
        self._base = {"id": "chatcmpl-" + uuid.uuid4().hex,
                      "object": "chat.completion.chunk",
                      "created": int(time.time()), "model": None}
        self._calls: dict[int, int] = {}     # output_index → index de l'appel
        self._items: dict[int, dict] = {}    # output_index → élément fini
        self._thought = False                # un résumé de réflexion a commencé
        self._done = False

    def feed(self, chunk: bytes) -> bytes:
        self._buf = (self._buf + chunk).replace(b"\r\n", b"\n")
        out = b""
        while b"\n\n" in self._buf:
            event, self._buf = self._buf.split(b"\n\n", 1)
            data = b"".join(line[5:].strip() for line in event.split(b"\n")
                            if line.startswith(b"data:"))
            if data and data != b"[DONE]":
                try:
                    out += self._event(json.loads(data))
                except (ValueError, AttributeError, TypeError) as exc:
                    log.warning("[responses] événement illisible : %s", exc)
        return out

    def finish(self) -> bytes:
        """Le flux coupé avant sa fin : le client le sait."""
        return b"" if self._done else _error_chunk("upstream stream ended early",
                                                   "upstream_error")

    def _event(self, ev: dict) -> bytes:
        kind = ev.get("type")
        if kind == "response.created":
            resp = ev.get("response") or {}
            self._base["id"] = resp.get("id") or self._base["id"]
            self._base["created"] = int(resp.get("created_at") or self._base["created"])
            self._base["model"] = resp.get("model")
            return _chunk(self._base, {"role": "assistant", "content": ""})
        if kind == "response.output_item.added":
            item = ev.get("item") or {}
            if item.get("type") == "function_call":
                n = self._calls[ev.get("output_index", 0)] = len(self._calls)
                return _chunk(self._base, {"tool_calls": [{
                    "index": n, "id": item.get("call_id"), "type": "function",
                    "function": {"name": item.get("name"), "arguments": ""}}]})
            return b""
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            return _chunk(self._base, {"content": str(ev.get("delta") or "")}) \
                if ev.get("delta") else b""
        if kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            return _chunk(self._base, {"reasoning_content": str(ev.get("delta") or "")}) \
                if ev.get("delta") else b""
        if kind == "response.reasoning_summary_part.added":
            # Les parties du résumé séparées comme dans une réponse entière.
            first, self._thought = not self._thought, True
            return b"" if first else _chunk(self._base, {"reasoning_content": "\n\n"})
        if kind == "response.function_call_arguments.delta":
            n = self._calls.get(ev.get("output_index", 0))
            if n is None or not ev.get("delta"):
                return b""
            return _chunk(self._base, {"tool_calls": [{
                "index": n, "function": {"arguments": str(ev["delta"])}}]})
        if kind == "response.output_item.done":
            self._items[ev.get("output_index", 0)] = ev.get("item") or {}
            return b""
        if kind in ("response.completed", "response.incomplete"):
            self._done = True
            resp = ev.get("response") or {}
            items = resp.get("output") or [self._items[i] for i in sorted(self._items)]
            _remember(list(items))
            return (_chunk(self._base, {}, finish=_finish(resp, bool(self._calls)))
                    + _chunk(self._base, {}, usage=_usage(resp.get("usage")))
                    + b"data: [DONE]\n\n")
        if kind in ("response.failed", "error"):
            self._done = True
            err = (ev.get("response") or {}).get("error") or ev.get("error") or ev
            return _error_chunk(str(err.get("message") or "upstream error"),
                                str(err.get("code") or err.get("type") or "upstream_error"))
        return b""


class Upstream(Adapted):
    """La réponse de /v1/responses, vue comme une réponse chat/completions.
    Une erreur a déjà la forme d'OpenAI : elle passe telle quelle."""

    def __init__(self, raw, stream: bool):
        sse = stream and raw.status_code < 400 \
            and "text/event-stream" in raw.headers.get("content-type", "")
        headers = {k: v for k, v in raw.headers.items()
                   if k.lower() in ("x-request-id", "retry-after")
                   or k.lower().startswith("x-ratelimit")}
        headers["content-type"] = ("text/event-stream; charset=utf-8"
                                   if sse else "application/json")
        super().__init__(raw, sse, headers)
        self._translator = StreamTranslator()

    def _feed(self, chunk: bytes) -> bytes:
        return self._translator.feed(chunk)

    def _tail(self) -> bytes:
        return self._translator.finish()

    def _whole(self, raw: bytes) -> bytes:
        if self.status_code >= 400:
            return raw
        try:
            return json.dumps(from_response(json.loads(raw)), ensure_ascii=False).encode()
        except (ValueError, AttributeError) as exc:
            log.warning("[responses] réponse illisible : %s", exc)
            return raw
