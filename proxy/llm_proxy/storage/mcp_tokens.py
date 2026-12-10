"""
Les JETONS DE COMPTE des serveurs MCP à jeton par compte
([tools.mcp.<serveur>] `per_account = true`) : chaque compte branche le
sien depuis la page (Configuration → MCP). Un jeton par (compte, serveur),
dans conversations.db, sauvegardé avec elle ; règles communes aux
magasins par compte : owned.py. Le jeton n'est jamais rendu à la page ni
au modèle : seul tools/mcp le lit, pour l'envoyer au serveur.

`disabled` : les outils (noms chez le serveur) que le compte a coupés pour
lui ; ils ne lui sont plus présentés.

Fonctions BLOQUANTES (SQLite) : à appeler par asyncio.to_thread.
"""

import json
import re
import time

from . import conversations, owned

MAX_TOKEN = 4000
MAX_DISABLED = 500
# Un succès n'est écrit qu'une fois par minute par (compte, serveur) ; un
# changement d'erreur, tout de suite.
TOUCH_EVERY = 60.0
_VISIBLE = re.compile(r"[\x21-\x7e]+")
_FIELDS = "server, created, last_used, last_error, disabled"

TokenError = owned.OwnedError

# (base, compte, serveur) → (dernière écriture, erreur écrite).
_touched: dict[tuple[str, str, str], tuple[float, str]] = {}


def _table(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS mcp_tokens (
        owner TEXT NOT NULL, server TEXT NOT NULL, token TEXT NOT NULL,
        created REAL NOT NULL, last_used REAL,
        last_error TEXT NOT NULL DEFAULT '',
        disabled TEXT NOT NULL DEFAULT '[]',
        PRIMARY KEY (owner, server))""")


_run = owned.runner(_table)


def clean(value, header: str) -> str:
    """Le jeton saisi, prêt à partir dans l'en-tête `header` : ASCII
    visible, borné. Pour `Authorization`, un « Bearer » collé est retiré
    (le proxy l'ajoute)."""
    token = str(value or "").strip()
    if header.lower() == "authorization" and token[:7].lower() == "bearer ":
        token = token[7:].strip()
    if not token:
        raise TokenError("un jeton est attendu")
    if len(token) > MAX_TOKEN:
        raise TokenError(f"jeton de {MAX_TOKEN} caractères au plus")
    if not _VISIBLE.fullmatch(token):
        raise TokenError("le jeton ne peut contenir que des caractères ASCII "
                         "visibles, sans espace")
    return token


def _meta(row) -> dict:
    server, created, last_used, last_error, disabled = row
    return {"server": server, "created": owned.seconds(created),
            "last_used": owned.seconds(last_used), "last_error": last_error,
            "disabled": json.loads(disabled)}


def listing(owner: str) -> list[dict]:
    """Les jetons du compte, SANS leur valeur."""
    rows = _run(lambda c: c.execute(
        f"SELECT {_FIELDS} FROM mcp_tokens WHERE owner = ? ORDER BY server",
        (owner,)).fetchall())
    return [_meta(r) for r in rows]


def put(owner: str, server: str, token: str) -> dict:
    """Pose (ou remplace) le jeton du compte ; l'erreur passée s'efface,
    les outils coupés restent."""
    def q(c):
        c.execute("""INSERT INTO mcp_tokens (owner, server, token, created)
            VALUES (?, ?, ?, ?) ON CONFLICT (owner, server) DO UPDATE SET
            token = excluded.token, last_error = ''""",
                  (owner, server, token, time.time()))
        return c.execute(f"SELECT {_FIELDS} FROM mcp_tokens WHERE owner = ? AND server = ?",
                         (owner, server)).fetchone()
    _touched.pop((conversations.DB_PATH, owner, server), None)
    return _meta(_run(q))


def delete(owner: str, server: str) -> int:
    _touched.pop((conversations.DB_PATH, owner, server), None)
    return _run(lambda c: c.execute(
        "DELETE FROM mcp_tokens WHERE owner = ? AND server = ?", (owner, server)).rowcount)


def token(owner: str, server: str) -> str | None:
    """Le jeton du compte pour ce serveur — pour tools/mcp seulement."""
    row = _run(lambda c: c.execute(
        "SELECT token FROM mcp_tokens WHERE owner = ? AND server = ?",
        (owner, server)).fetchone())
    return row[0] if row else None


def holders(server: str) -> dict[str, frozenset]:
    """Les comptes qui ont un jeton pour ce serveur → leurs outils coupés."""
    rows = _run(lambda c: c.execute(
        "SELECT owner, disabled FROM mcp_tokens WHERE server = ?", (server,)).fetchall())
    return {owner: frozenset(json.loads(disabled)) for owner, disabled in rows}


def set_disabled(owner: str, server: str, names) -> dict:
    """Les outils (noms chez le serveur) que le compte coupe pour lui."""
    if not isinstance(names, list) or len(names) > MAX_DISABLED \
            or not all(isinstance(n, str) and 0 < len(n) <= 200 for n in names):
        raise TokenError("`disabled` : une liste de noms d'outils")

    def q(c):
        n = c.execute("UPDATE mcp_tokens SET disabled = ? WHERE owner = ? AND server = ?",
                      (json.dumps(sorted(set(names))), owner, server)).rowcount
        if not n:
            raise TokenError("aucun jeton pour ce serveur", 404)
        return c.execute(f"SELECT {_FIELDS} FROM mcp_tokens WHERE owner = ? AND server = ?",
                         (owner, server)).fetchone()
    return _meta(_run(q))


def used(owner: str, server: str, error: str = "") -> None:
    """Un échange avec le jeton du compte, réussi («») ou non (son
    erreur, pour la page)."""
    key, now = (conversations.DB_PATH, owner, server), time.time()
    last, said = _touched.get(key, (0.0, ""))
    if error == said and now - last < TOUCH_EVERY:
        return
    _touched[key] = (now, error)
    _run(lambda c: c.execute(
        "UPDATE mcp_tokens SET last_used = ?, last_error = ? WHERE owner = ? AND server = ?",
        (now, error[:500], owner, server)))
