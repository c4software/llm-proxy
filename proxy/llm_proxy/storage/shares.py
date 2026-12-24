"""
Les PARTAGES : une conversation de l'historique lisible SANS COMPTE par qui
a son lien, /share/<jeton> (ui/share_routes.py). Au plus un par
conversation.

Un partage est une COPIE figée au moment où il est fait : la suite de la
conversation n'y paraît qu'une fois le partage refait, au même lien. La
copie ne contient que ce que `public` y met, champ par champ :

  toujours       les questions et les réponses, leurs images et leur audio,
                 les sources, le nom du modèle, ce qui a écrit une question
                 à la place de l'utilisateur (webhook, rappel…), une réponse
                 incomplète ; le NOM des autres fichiers
  sur demande    (`details`) le raisonnement et les appels d'outils :
                 arguments et début des résultats
  jamais         le prompt système, le contenu des fichiers joints ou
                 produits (ni un lien vers eux), les artifacts, les résumés,
                 les messages d'erreur, le compte

Les images restent dans la table `assets` de l'historique : la copie en
tient la liste, seule servie par le lien, et conversations.save ne les
efface pas tant qu'elle les cite. Supprimer la conversation supprime son
partage ; un partage échu est effacé à l'opération suivante.

  create(owner, cid, days, details, base)
                                 fait ou refait le partage → son état ;
                                 `days` : sa durée, 0 sans limite ; `base` :
                                 la révision que voit la page (Conflict si ce
                                 n'est plus elle), None sans contrôle
  listing(owner)                 l'état de chaque partage du compte :
                                 {token, conversation, title, days, created,
                                 expires (ms, None sans limite), details,
                                 changed (modifiée depuis)}
  revoke(owner, cid)
  read(token)                    (compte, copie) ; None si inconnu ou échu
  asset(token, aid)              (compte, (type, nom, octets)) d'une image
                                 de la copie

Même base que l'historique (conversations.db), qui en crée la table.
"""

import json
import re
import secrets
import time
from urllib.parse import unquote

from ..core import config
from . import conversations, files
from .conversations import Conflict, HistoryError

ENABLED = config.flag("ui.share", False)
# L'adresse des liens, quand elle n'est pas celle de [files].public_url : un
# nom public qui n'ouvre que /share/. Vide : celle de la page.
PUBLIC_URL = config.text("ui.share_public_url", "").rstrip("/") or files.PUBLIC_URL
# Les durées proposées, en jours (0 : sans limite), et la première choisie.
DAYS = (1, 7, 30, 0)
DEFAULT_DAYS = 7
# Ce que la copie garde d'une puce d'outil, et des positions d'un tour
# (chat/turn.js, timeline) : jamais les appels eux-mêmes, au résultat entier.
_CHIP = ("id", "name", "arguments", "status", "chars", "preview")
_ENDS = ("reasoningEnd", "contentEnd", "toolsEnd")
_ENDED = ("done", "error", "limit")
# Ce qui a écrit un message à la place de l'utilisateur, et ce qui dit une
# réponse incomplète (chat/ChatPanel.vue).
_ORIGINS = ("webhook", "reminder", "task", "wakeup")
_PARTIAL = ("error", "cut", "interrupted", "waiting", "run", "step")
# Une réponse que le proxy écrit depuis plus longtemps ne finira plus : il a
# redémarré pendant le tour (SERVER_STALE de la page).
STALE = 30 * 60
# Le lien d'un fichier rendu par un outil (storage/files.py) s'ouvre sans clé :
# il n'est pas dans la copie, seul le nom du fichier y est. Le jeton a 32
# caractères : l'adresse d'une autre API (/v1/files/file-…) reste. Écrit aussi
# en JSON (`\\/`, `\\u002f`) ou encodé (`%2F`), une ou plusieurs fois ; dans son
# nom (files.safe_name), seuls les accents sont encodés. Quantificateurs
# possessifs (`*+`) : le texte vient d'un tiers (un webhook), le coût reste
# proportionnel à sa taille.
_SEP = r"(?:\\{0,4}(?:/|u002[Ff])|%(?:25){0,3}2[Ff]){1,3}"
_HOST = r"https?:[^\s()<>\"'`:]{0,300}?(?::\d{1,5}[^\s()<>\"'`:]{0,300}?)?"
_FILE_URL = (rf"(?:{_HOST})?{_SEP}v1{_SEP}files{_SEP}[\w-]{{32}}(?![A-Za-z0-9-])"
             rf"(?:{_SEP}((?:[\w.~-]|%[89A-Fa-f][0-9A-Fa-f])*+))?(?:[?#][\w.%&=-]*+)?")
_FILE_LINK = re.compile(rf"!?\[[^\[\]\n]{{0,500}}+\]\([ \t]{{0,9}}<?{_FILE_URL}>?"
                        r"(?:[ \t]+\"[^\"\n]{0,200}+\")?[ \t]{0,9}\)")
_FILE_BARE = re.compile(_FILE_URL)

_COLS = ("s.token, s.conversation, s.title, s.created, s.expires, s.details, "
         "s.rev IS NOT c.rev")
_FROM = ("FROM shares s LEFT JOIN conversations c "
         "ON c.owner = s.owner AND c.id = s.conversation ")


def _dicts(value) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _raw(value) -> str:
    return value if isinstance(value, str) else ""


def _name(m: re.Match) -> str:
    return unquote(m[1] or "") or "fichier"


def _text(value) -> str:
    """Un texte de la copie, sans lien vers un fichier du proxy."""
    text = _raw(value)
    for _ in range(2):               # une image est elle-même dans un lien
        text = _FILE_LINK.sub(lambda m: f"`{_name(m)}` *(fichier non partagé)*", text)
    return _FILE_BARE.sub(_name, text)


def _cleaned(value, ends: list[int]) -> tuple[str, dict[int, int]]:
    """_text(value), et où y tombent les positions `ends` — comptées comme
    JavaScript les compte, en unités UTF-16. Aucune si l'une coupe un lien."""
    raw = _raw(value).encode("utf-16-le", "surrogatepass")
    parts, moved, at, size = [], {}, 0, 0
    for end in sorted({*ends, len(raw) // 2}):
        part = raw[2 * at:2 * end].decode("utf-16-le", "surrogatepass")
        parts.append(_text(part).encode("utf-16-le", "surrogatepass"))
        size += len(parts[-1]) // 2
        moved[end], at = size, end
    text = b"".join(parts).decode("utf-16-le", "replace")
    return (_text(text), {}) if _FILE_BARE.search(text) else (text, moved)


def _turns(m: dict, out: dict) -> None:
    """Le raisonnement d'une réponse, ses puces, et ses tours et coupures :
    leur texte, où il finit (chat/turn.js, timeline), et les seuls
    identifiants de leurs appels."""
    def placed(st):
        return all(type(st.get(k)) is int and st[k] >= 0 for k in _ENDS)
    marks = {key: _dicts(m.get(key)) for key in ("steps", "cuts")}
    known = [st for sts in marks.values() for st in sts if placed(st)]
    out["reasoning"], reasoning = _cleaned(m.get("reasoning"), [st["reasoningEnd"] for st in known])
    out["content"], content = _cleaned(m.get("content"), [st["contentEnd"] for st in known])
    out["tools"] = [_chip(t) for t in _dicts(m.get("tools"))]
    for key, sts in marks.items():
        out[key] = [{"content": _text(st.get("content")),
                     "calls": [{"id": _raw(c.get("id"))} for c in _dicts(st.get("calls"))],
                     **({"reasoningEnd": reasoning[st["reasoningEnd"]], "contentEnd": content[st["contentEnd"]],
                         "toolsEnd": st["toolsEnd"]} if placed(st) and reasoning and content else {})}
                    for st in sts]


def _chip(t: dict) -> dict:
    """Une puce d'outil. Un appel resté sans résultat ne « court » plus."""
    out = {k: _text(t[k]) if isinstance(t[k], str) else t[k] for k in _CHIP if k in t}
    return out if out.get("status") in _ENDED else {**out, "status": "error"}


def _attachment(a: dict, assets: list[str]) -> dict:
    """Une pièce jointe : son nom ; une image ou un audio de l'historique,
    aussi son identifiant (`asset`), noté dans `assets`."""
    out = {"kind": _raw(a.get("kind")), "name": _text(a.get("name"))}
    url = _raw(a.get("data"))
    aid = url.removeprefix(conversations.ASSET_PATH)
    if out["kind"] in ("image", "audio") and aid != url and conversations.valid_id(aid):
        out["asset"] = aid
        assets.append(aid)
    return out


def _source(s: dict) -> dict | None:
    url = _raw(s.get("url"))
    if not url.startswith(("https://", "http://")) or _FILE_BARE.search(url):
        return None
    return {"url": url, "title": _text(s.get("title"))}


def _seconds(value) -> float:
    return value / 1000 if isinstance(value, (int, float)) else 0.0


def _partial(m: dict) -> bool:
    """La réponse est-elle incomplète ? Marquée ainsi, ou quittée en chemin
    sans que la page l'ait rouverte depuis (prepareConv, `midway`)."""
    return any(m.get(k) for k in (*_PARTIAL, "serverTurn")) \
        or any(t.get("status") not in _ENDED for t in _dicts(m.get("tools"))) \
        or bool(m.get("started") and not m.get("duration")
                and not any(m.get(k) for k in ("image", "voice", "asr")))


def public(doc: dict, details: bool) -> tuple[dict, list[str]]:
    """La copie partagée d'un document de l'historique, et ses images."""
    assets: list[str] = []
    messages = []
    for m in _dicts(doc.get("messages")):
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        if m.get("serverTurn") and not m.get("task") and time.time() - _seconds(m.get("started")) < STALE:
            raise HistoryError("le proxy écrit encore dans cette conversation : "
                               "la partager une fois la réponse finie", 409)
        out = {"id": str(m.get("id") or len(messages)), "role": role,
               "content": _text(m.get("content"))}
        if joined := [_attachment(a, assets) for a in _dicts(m.get("attachments"))]:
            out["attachments"] = joined
        if role == "user":
            if origin := next((k for k in _ORIGINS if m.get(k)), None):
                out["origin"] = origin
        else:
            out["model"] = _raw(m.get("model"))
            out["sources"] = [s for s in map(_source, _dicts(m.get("sources"))) if s]
            out["files"] = [{"name": _text(f.get("name"))} for f in _dicts(m.get("files"))]
            out["partial"] = _partial(m)
            if details:
                _turns(m, out)
        if any(out.get(k) for k in ("content", "attachments", "files", "partial", "reasoning", "tools")):
            messages.append(out)
    return {"messages": messages}, assets


def _run(fn):
    """fn(conn), pour un compte : les copies échues partent, supprimées aussi."""
    def q(c):
        before = c.total_changes
        c.execute("DELETE FROM shares WHERE expires <= ?", (time.time(),))
        out = fn(c)
        if c.total_changes > before:
            conversations.reclaim(c)
        return out
    return conversations.run(q)


def _state(row) -> dict:
    token, cid, title, created, expires, details, changed = row
    return {"token": token, "conversation": cid, "title": title,
            "days": 0 if expires is None else round((expires - created) / 86400),
            "created": round(created * 1000),
            "expires": None if expires is None else round(expires * 1000),
            "details": bool(details), "changed": bool(changed)}


def create(owner: str, cid: str, days: int, details: bool, base: int | None = None) -> dict:
    conversations.check_id(cid)
    if days not in DAYS:
        raise HistoryError(f"durée attendue, en jours : {', '.join(map(str, DAYS))} (0 : sans limite)")

    def q(c):
        row = c.execute("SELECT doc, title, rev FROM conversations WHERE owner = ? AND id = ?",
                        (owner, cid)).fetchone()
        if row is None:
            raise HistoryError("conversation inconnue", 404)
        if base is not None and base != row[2]:
            raise Conflict(row[2])
        shown, assets = public(json.loads(row[0]), details)
        if not shown["messages"]:
            raise HistoryError("rien à partager : la conversation est vide")
        text = json.dumps(shown, ensure_ascii=False, separators=(",", ":"))
        old = c.execute("SELECT token, length(doc) FROM shares WHERE owner = ? AND conversation = ?",
                        (owner, cid)).fetchone() or (secrets.token_urlsafe(24), 0)
        conversations.check_room(c, owner, len(text) - old[1])
        now = time.time()
        c.execute("INSERT OR REPLACE INTO shares (token, owner, conversation, title, doc, assets, "
                  "details, rev, created, expires) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (old[0], owner, cid, _text(row[1]), text, json.dumps(assets), int(details), row[2],
                   now, now + days * 86400 if days else None))
        return _state(c.execute(f"SELECT {_COLS} {_FROM} WHERE s.token = ?", (old[0],)).fetchone())
    return _run(q)


def listing(owner: str) -> list[dict]:
    return [_state(r) for r in _run(lambda c: c.execute(
        f"SELECT {_COLS} {_FROM} WHERE s.owner = ? ORDER BY s.created DESC",
        (owner,)).fetchall())]


def revoke(owner: str, cid: str) -> int:
    conversations.check_id(cid)
    return _run(lambda c: c.execute("DELETE FROM shares WHERE owner = ? AND conversation = ?",
                                    (owner, cid)).rowcount)


def _opened(conn, token: str, columns: str):
    """Le partage encore ouvert, par son jeton. Une LECTURE : un inconnu ne
    fait rien écrire dans la base de l'historique."""
    return conn.execute(f"SELECT owner, {columns} FROM shares "
                        "WHERE token = ? AND (expires IS NULL OR expires > ?)",
                        (token, time.time())).fetchone()


def read(token: str) -> tuple[str, dict] | None:
    row = conversations.run(lambda c: _opened(c, token, "title, created, doc"))
    if row is None:
        return None
    owner, title, created, doc = row
    return owner, {"title": title, "created": round(created * 1000), **json.loads(doc)}


def asset(token: str, aid: str) -> tuple[str, tuple[str, str, bytes]] | None:
    def q(c):
        row = _opened(c, token, "conversation, assets")
        if row is None or aid not in json.loads(row[2]):
            return None
        found = c.execute("SELECT type, name, data FROM assets "
                          "WHERE owner = ? AND conversation = ? AND id = ?",
                          (row[0], row[1], aid)).fetchone()
        return found and (row[0], found)
    return conversations.run(q)
