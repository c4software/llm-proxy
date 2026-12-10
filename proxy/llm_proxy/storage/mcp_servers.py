"""
Les SERVEURS MCP PERSONNELS : ceux qu'un compte ajoute lui-même
(Configuration → MCP), avec [user_mcp].enabled. Un nom (le préfixe de ses
outils, `<nom>_<outil>`), une adresse, et une connexion : aucune, ou une
clé envoyée dans un en-tête (`header` ; `Authorization` → « Bearer
<clé> »), plus des en-têtes supplémentaires (`extra`). La clé et les
valeurs d'`extra` sont des secrets : jamais rendues, à la page comme au
modèle ; la page n'en voit que les noms. Une valeur vide à la modification
garde l'ancienne, sauf si l'adresse change d'origine : un secret ne part
pas, sans être redonné, vers un autre hôte (comme backends.py).

`disabled` : les outils (noms chez le serveur) que le compte a coupés.

Le nom d'un serveur partagé ([tools.mcp.<nom>]) est pris : l'appelant
donne ces noms (`reserved`). Rangé dans conversations.db, sauvegardé avec
lui ; règles communes aux magasins par compte : owned.py. Le serveur
lui-même (lien, découverte, appels) : tools/mcp/personal.py.

Fonctions BLOQUANTES (SQLite) : à appeler par asyncio.to_thread.
"""

import json
import secrets
import time
from urllib.parse import urlsplit

from ..core import config
from ..core.httputil import origin
from ..tools.mcp.protocol import NAME, header_name, header_text
from . import conversations, mcp_tokens, owned

MAX_PER_USER = config.integer("user_mcp.max_per_user", 10)
MAX_EXTRA = 16
MAX_DISABLED = mcp_tokens.MAX_DISABLED
# Un succès n'est écrit qu'une fois par minute par serveur ; un
# changement d'erreur, tout de suite (comme mcp_tokens).
TOUCH_EVERY = mcp_tokens.TOUCH_EVERY
_FIELDS = "id, name, url, header, key != '', extra, disabled, created, last_used, last_error"

McpServerError = owned.OwnedError

# (base, compte, id) → (dernière écriture, erreur écrite).
_touched: dict[tuple[str, str, str], tuple[float, str]] = {}


def _table(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS mcp_servers (
        owner TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL,
        url TEXT NOT NULL, header TEXT NOT NULL DEFAULT '',
        key TEXT NOT NULL DEFAULT '', extra TEXT NOT NULL DEFAULT '{}',
        disabled TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL,
        last_used REAL, last_error TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (owner, id))""")


_run = owned.runner(_table)


def _meta(row) -> dict:
    """Une ligne pour la page : ni la clé ni les valeurs des en-têtes."""
    sid, name, url, header, has_key, extra, disabled, created, last_used, last_error = row
    return {"id": sid, "name": name, "url": url, "header": header,
            "has_key": bool(has_key), "extra": sorted(json.loads(extra or "{}")),
            "disabled": json.loads(disabled or "[]"),
            "created": owned.seconds(created), "last_used": owned.seconds(last_used),
            "last_error": last_error}


def _fields(body, reserved) -> dict:
    """Les champs d'un serveur, vérifiés ; une clé ou une valeur d'en-tête
    «» = non donnée (gardée à la modification)."""
    owned.body(body)
    name = str(body.get("name") or "").strip()
    if not NAME.fullmatch(name):
        raise McpServerError("nom : 1 à 32 caractères parmi lettres, chiffres, « _ » "
                             "et « - » (c'est le préfixe de ses outils)")
    if name.casefold() in {r.casefold() for r in reserved}:
        raise McpServerError(f"« {name} » est le nom d'un serveur partagé du proxy", 409)
    url = owned.http_url(str(body.get("url") or "").strip(), "l'adresse du serveur, une URL")
    if "@" in urlsplit(url).netloc:
        raise McpServerError("pas d'identifiants dans l'adresse : la clé a son propre champ")
    header = str(body.get("header") or "").strip()
    try:
        if header:
            header = header_name(header)
        extra = body.get("extra") or {}
        if not isinstance(extra, dict) or len(extra) > MAX_EXTRA:
            raise ValueError(f"`extra` : au plus {MAX_EXTRA} en-têtes {{nom: valeur}}")
        heads, seen = {}, {header.lower()} if header else set()
        for key, value in extra.items():
            key = header_name(str(key).strip())
            if key.lower() in seen:
                raise ValueError(f"en-tête « {key} » en double")
            seen.add(key.lower())
            heads[key] = "" if value in (None, "") else header_text(value)
    except ValueError as exc:
        raise McpServerError(str(exc)) from None
    key = str(body.get("key") or "").strip()
    if key:
        if not header:
            raise McpServerError("une clé demande l'en-tête qui la porte (`header`)")
        key = mcp_tokens.clean(key, header)
    return {"name": name, "url": url, "header": header, "key": key, "extra": heads}


def _clash(c, f: dict, owner: str, but: str = "") -> None:
    if owned.taken(c, "mcp_servers", owner, f["name"], but):
        raise McpServerError("un de vos serveurs MCP porte déjà ce nom", 409)


def _one(c, owner: str, sid: str):
    return c.execute(f"SELECT {_FIELDS} FROM mcp_servers WHERE owner = ? AND id = ?",
                     (owner, sid)).fetchone()


def listing(owner: str) -> list[dict]:
    """Les serveurs du compte, sans secret : pour la page."""
    rows = _run(lambda c: c.execute(
        f"SELECT {_FIELDS} FROM mcp_servers WHERE owner = ? ORDER BY created, id",
        (owner,)).fetchall())
    return [_meta(r) for r in rows]


def get(owner: str, sid: str) -> dict:
    owned.check_id(sid, "serveur MCP")
    row = _run(lambda c: _one(c, owner, sid))
    if row is None:
        raise McpServerError("serveur MCP inconnu", 404)
    return _meta(row)


def create(owner: str, body, reserved=frozenset()) -> dict:
    f = _fields(body, reserved)
    if any(v == "" for v in f["extra"].values()):
        raise McpServerError("une valeur est attendue pour chaque en-tête")
    if f["header"] and not f["key"]:
        raise McpServerError("une clé est attendue (ou aucune méthode de connexion)")
    sid = secrets.token_urlsafe(12)

    def q(c):
        owned.room(c, "mcp_servers", owner, MAX_PER_USER, "serveurs MCP")
        _clash(c, f, owner)
        c.execute("INSERT INTO mcp_servers (owner, id, name, url, header, key, extra, "
                  "created) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (owner, sid, f["name"], f["url"], f["header"], f["key"],
                   json.dumps(f["extra"], ensure_ascii=False), time.time()))
        return _one(c, owner, sid)
    return _meta(_run(q))


def _kept(old_url: str, new_url: str, value: str, old: str, what: str) -> str:
    """Une valeur secrète : la nouvelle, ou l'ancienne si elle n'est pas
    redonnée et que l'adresse garde son origine."""
    if value:
        return value
    if not old:
        raise McpServerError(f"{what} : une valeur est attendue")
    if origin(old_url) != origin(new_url):
        raise McpServerError(f"l'adresse change d'origine : redonner {what}")
    return old


def update(owner: str, sid: str, body, reserved=frozenset()) -> dict:
    """Le serveur `sid` du compte. Clé ou valeur d'en-tête vide : gardée,
    sauf si l'adresse change d'origine. Changer d'en-tête de clé, ou
    passer à « aucune », ne garde rien."""
    owned.check_id(sid, "serveur MCP")
    f = _fields(body, reserved)

    def q(c):
        old = c.execute("SELECT url, header, key, extra FROM mcp_servers "
                        "WHERE owner = ? AND id = ?", (owner, sid)).fetchone()
        if old is None:
            raise McpServerError("serveur MCP inconnu", 404)
        url, header, key, extra = old
        new_key = ""
        if f["header"]:
            same = header.lower() == f["header"].lower()
            new_key = _kept(url, f["url"], f["key"], key if same else "", "la clé")
        olds = {k.lower(): v for k, v in json.loads(extra or "{}").items()}
        heads = {k: _kept(url, f["url"], v, olds.get(k.lower(), ""), f"l'en-tête « {k} »")
                 for k, v in f["extra"].items()}
        _clash(c, f, owner, sid)
        c.execute("UPDATE mcp_servers SET name = ?, url = ?, header = ?, key = ?, extra = ?, "
                  "last_error = '' WHERE owner = ? AND id = ?",
                  (f["name"], f["url"], f["header"], new_key,
                   json.dumps(heads, ensure_ascii=False), owner, sid))
        return _one(c, owner, sid)
    _touched.pop((conversations.DB_PATH, owner, sid), None)
    return _meta(_run(q))


def delete(owner: str, sid: str) -> int:
    owned.check_id(sid, "serveur MCP")
    _touched.pop((conversations.DB_PATH, owner, sid), None)
    return _run(lambda c: c.execute(
        "DELETE FROM mcp_servers WHERE owner = ? AND id = ?", (owner, sid)).rowcount)


def set_disabled(owner: str, sid: str, names) -> dict:
    """Les outils (noms chez le serveur) que le compte coupe."""
    owned.check_id(sid, "serveur MCP")
    if not isinstance(names, list) or len(names) > MAX_DISABLED \
            or not all(isinstance(n, str) and 0 < len(n) <= 200 for n in names):
        raise McpServerError("`disabled` : une liste de noms d'outils")

    def q(c):
        n = c.execute("UPDATE mcp_servers SET disabled = ? WHERE owner = ? AND id = ?",
                      (json.dumps(sorted(set(names))), owner, sid)).rowcount
        if not n:
            raise McpServerError("serveur MCP inconnu", 404)
        return _one(c, owner, sid)
    return _meta(_run(q))


def rows(owner: str | None = None) -> list[dict]:
    """Les serveurs, secrets COMPRIS : pour tools/mcp/personal.py
    seulement ; ceux d'un compte, ou de tous."""
    where, args = ("WHERE owner = ?", (owner,)) if owner is not None else ("", ())
    got = _run(lambda c: c.execute(
        f"SELECT owner, id, name, url, header, key, extra, disabled FROM mcp_servers "
        f"{where} ORDER BY created, id", args).fetchall())
    return [{"owner": o, "id": i, "name": n, "url": u, "header": h, "key": k,
             "extra": json.loads(e or "{}"), "disabled": frozenset(json.loads(d or "[]"))}
            for o, i, n, u, h, k, e, d in got]


def secret(owner: str, sid: str) -> dict | None:
    """Une ligne, secrets compris (l'essai d'un serveur déjà enregistré)."""
    owned.check_id(sid, "serveur MCP")
    return next((r for r in rows(owner) if r["id"] == sid), None)


def owners() -> set[str]:
    return {o for o, in _run(lambda c: c.execute(
        "SELECT DISTINCT owner FROM mcp_servers").fetchall())}


def used(owner: str, sid: str, error: str = "") -> None:
    """Un échange avec le serveur, réussi («») ou non (son erreur, pour la
    page)."""
    key, now = (conversations.DB_PATH, owner, sid), time.time()
    last, said = _touched.get(key, (0.0, ""))
    if error == said and now - last < TOUCH_EVERY:
        return
    _touched[key] = (now, error)
    _run(lambda c: c.execute(
        "UPDATE mcp_servers SET last_used = ?, last_error = ? WHERE owner = ? AND id = ?",
        (now, error[:500], owner, sid)))
