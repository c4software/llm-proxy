"""
L'HISTORIQUE du chat de la page : les conversations et leurs images,
gardées en base et liées au COMPTE connecté (auth.ui_client : le compte
OIDC, sinon le condensé de la clé de la page ; «» pour un proxy ouvert).
Le même compte retrouve donc ses conversations d'un navigateur ou d'un
appareil à l'autre. Une conversation incognito n'est jamais envoyée.

  conversations  une ligne par conversation : son document JSON tel que la
                 page le tient (messages, réglages, artifacts, fichiers
                 produits — tout ce qui est du texte), son titre et ses
                 dates pour la liste
  assets         les IMAGES (jointes, générées, retouchées), l'audio et les
                 FICHIERS produits par un outil de la page (une archive, un
                 PDF…), à part : le document n'en garde que l'adresse,
                 /ui/assets/<id>. Seules les images matricielles (PNG, JPEG,
                 GIF, WebP) et l'audio, reconnus à leurs octets, sont servis
                 en ligne ; un fichier produit l'est en téléchargement, sous
                 l'origine de la page sans que rien n'y s'exécute
                 (files.served_headers).

Une image que plus aucun message de sa conversation ne cite (réponse
régénérée, message modifié) est effacée au prochain enregistrement de la
conversation, celle d'une conversation qui n'existe pas à la prochaine
lecture de la liste — passé un délai : celle qui vient d'être envoyée
attend que le document qui la cite arrive. La base est en auto_vacuum
INCREMENTAL : après chaque effacement, les pages libérées sont rendues au
disque (sans cela, le fichier ne rétrécit jamais). Une base créée avant
ce réglage le prend une fois pour toutes, proxy arrêté :
  sqlite3 data/conversations.db "PRAGMA auto_vacuum=INCREMENTAL; VACUUM;"

Chaque conversation a une RÉVISION (`rev`), comptée par le proxy : un
enregistrement qui dit sur laquelle il s'appuie (If-Match) est refusé
(409) si un autre onglet ou appareil l'a remplacée entre-temps — sans
elle, le dernier qui écrit gagnerait en silence. Un enregistrement qui
ne la donne pas (une page d'avant) passe comme avant. Une base d'avant
reçoit la colonne à sa première ouverture (révision 0).

Bornes par compte (taille d'un document, d'une image, du tout), pour
qu'une page qui boucle ne remplisse pas le disque. SQLite, comme la
mémoire (memories.py) : une connexion par opération sous un verrou,
appelée hors de la boucle d'événements.
"""

import json
import re
import secrets
import sqlite3
import time
import unicodedata

from ..core import config
from ..core.sqlite_store import Store
from . import files

DB_PATH = config.resolve(config.text("ui.conversations_database", "conversations.db"))
MAX_DOC_BYTES = config.integer("ui.conversation_max_bytes", 20_000_000)
MAX_TITLE = 200                # caractères du titre gardé
MAX_ASSET_BYTES = config.integer("ui.asset_max_bytes", 20_000_000)
MAX_TOTAL_BYTES = config.integer("ui.history_max_bytes", 2_000_000_000)
ASSET_PATH = "/ui/assets/"
# Le type gardé d'un fichier produit qui n'est ni image ni audio.
DOWNLOAD = "application/octet-stream"
# Une image envoyée et pas encore citée n'est pas effacée avant ce délai.
ORPHAN_GRACE = 600.0
MAX_ID = 64
_ID = re.compile(r"[A-Za-z0-9_-]{1,%d}\Z" % MAX_ID)
_CITED = re.compile(re.escape(ASSET_PATH) + r"([A-Za-z0-9_-]{1,%d})" % MAX_ID)


class Conflict(Exception):
    """La conversation a changé depuis la révision annoncée (409)."""

    def __init__(self, rev: int):
        super().__init__(f"conversation modifiée ailleurs (révision {rev})")
        self.rev = rev


class HistoryError(Exception):
    """Une opération refusée ; le message est pour la page. `status` : le
    code HTTP à rendre (400 requête, 404 inconnu, 413 bornes atteintes)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _setup(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS conversations (
        owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
        created REAL NOT NULL, updated REAL NOT NULL, doc TEXT NOT NULL,
        PRIMARY KEY (owner, id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS assets (
        owner TEXT NOT NULL, id TEXT NOT NULL, conversation TEXT NOT NULL,
        type TEXT NOT NULL, name TEXT NOT NULL, data BLOB NOT NULL,
        created REAL NOT NULL, PRIMARY KEY (owner, id))""")
    # Les partages par un lien (shares.py) : ici, l'historique en dépend
    # (images gardées, suppression, place prise).
    conn.execute("""CREATE TABLE IF NOT EXISTS shares (
        token TEXT PRIMARY KEY, owner TEXT NOT NULL, conversation TEXT NOT NULL,
        title TEXT NOT NULL, doc TEXT NOT NULL, assets TEXT NOT NULL,
        details INTEGER NOT NULL, rev INTEGER NOT NULL,
        created REAL NOT NULL, expires REAL, UNIQUE (owner, conversation))""")
    conn.execute("CREATE INDEX IF NOT EXISTS assets_conv "
                 "ON assets (owner, conversation)")
    conn.execute("CREATE INDEX IF NOT EXISTS conversations_recent "
                 "ON conversations (owner, updated DESC)")
    # Une base d'avant les révisions : la colonne, à 0.
    cols = {row[1] for row in conn.execute("PRAGMA table_info(conversations)")}
    if "rev" not in cols:
        conn.execute("ALTER TABLE conversations ADD COLUMN rev INTEGER NOT NULL DEFAULT 0")


# auto_vacuum : pris à la création de la base seulement (avant le passage
# en WAL, qui écrit déjà son en-tête) ; sinon sans effet jusqu'à un VACUUM.
_store = Store(lambda: DB_PATH, _setup,
               before=("PRAGMA auto_vacuum=INCREMENTAL",))


def reclaim(conn) -> None:
    """Rend au disque les pages libérées (sans effet hors auto_vacuum
    INCREMENTAL). Le pragma libère une page par pas : tout lire."""
    conn.execute("PRAGMA incremental_vacuum").fetchall()


def run(fn):
    """fn(conn) sous le verrou, dans une transaction."""
    return _store.run(fn)


def valid_id(value) -> bool:
    """Identifiant sûr pour une table de conversations.db."""
    return isinstance(value, str) and bool(_ID.match(value))


_reclaim = reclaim
_run = run


def check_id(cid) -> str:
    if not valid_id(cid):
        raise HistoryError("identifiant de conversation invalide")
    return cid


_check_id = check_id


def _used(conn, owner: str) -> int:
    docs, = conn.execute("SELECT coalesce(sum(length(doc)), 0) FROM conversations "
                         "WHERE owner = ?", (owner,)).fetchone()
    blobs, = conn.execute("SELECT coalesce(sum(length(data)), 0) FROM assets "
                          "WHERE owner = ?", (owner,)).fetchone()
    copies, = conn.execute("SELECT coalesce(sum(length(doc)), 0) FROM shares "
                           "WHERE owner = ?", (owner,)).fetchone()
    return docs + blobs + copies


def check_room(conn, owner: str, more: int) -> None:
    """Refuse (413) `more` caractères ou octets de plus au-delà de
    MAX_TOTAL_BYTES."""
    if _used(conn, owner) + more > MAX_TOTAL_BYTES:
        raise HistoryError("historique plein : supprimez d'anciennes "
                           "conversations", 413)


def list_all(owner: str) -> list[dict]:
    """Les conversations du compte, documents complets, la plus récente
    d'abord. Au passage, les images d'une conversation qui n'existe pas
    (jamais enregistrée, ou supprimée pendant leur envoi) sont effacées,
    passé ORPHAN_GRACE."""
    def q(c):
        if c.execute("DELETE FROM assets WHERE owner = ? AND created < ? AND NOT EXISTS "
                     "(SELECT 1 FROM conversations v WHERE v.owner = assets.owner "
                     "AND v.id = assets.conversation)",
                     (owner, time.time() - ORPHAN_GRACE)).rowcount:
            _reclaim(c)
        return c.execute("SELECT doc FROM conversations WHERE owner = ? "
                         "ORDER BY updated DESC", (owner,)).fetchall()
    rows = _run(q)
    out = []
    for doc, in rows:
        try:
            out.append(json.loads(doc))
        except ValueError:
            continue
    return out


# Le résumé d'une conversation pour le menu : sans ses messages.
_SUMMARY = ("SELECT id, title, created, updated, "
            "coalesce(json_array_length(doc, '$.messages'), 0), rev FROM conversations ")


def _summary(row) -> dict:
    cid, title, created, updated, count, rev = row
    # Les dates de la page : des millisecondes.
    return {"id": cid, "title": title, "created": round(created * 1000),
            "updated": round(updated * 1000), "count": count, "rev": rev}


def summaries(owner: str, limit: int, offset: int = 0) -> list[dict]:
    """Une page de la liste du menu, la plus récente d'abord."""
    rows = _run(lambda c: c.execute(
        _SUMMARY + "WHERE owner = ? ORDER BY updated DESC, id LIMIT ? OFFSET ?",
        (owner, limit, offset)).fetchall())
    return [_summary(r) for r in rows]


def get(owner: str, cid: str) -> dict | None:
    """Le document complet d'une conversation, sa révision en `rev` ; None
    si inconnue."""
    _check_id(cid)
    row = _run(lambda c: c.execute(
        "SELECT doc, rev FROM conversations WHERE owner = ? AND id = ?",
        (owner, cid)).fetchone())
    if not row:
        return None
    try:
        doc = json.loads(row[0])
    except ValueError:
        return None
    if isinstance(doc, dict):
        doc["rev"] = row[1]
    return doc


def fold(text) -> str:
    """Sans casse ni accents : la recherche du menu (chat/store.js)."""
    return "".join(ch for ch in unicodedata.normalize("NFD", str(text or ""))
                   if not unicodedata.combining(ch)).lower()


def search(owner: str, query: str, limit: int) -> list[dict]:
    """Les résumés des conversations dont le titre ou le texte d'un message
    contient chaque mot de `query`, la plus récente d'abord."""
    words = fold(query).split()
    if not words:
        return []
    rows = _run(lambda c: c.execute(
        "SELECT id, title, created, updated, doc, rev FROM conversations "
        "WHERE owner = ? ORDER BY updated DESC, id", (owner,)).fetchall())
    out = []
    for cid, title, created, updated, doc, rev in rows:
        try:
            messages = json.loads(doc).get("messages") or []
        except (ValueError, AttributeError):
            continue
        text = fold(title + "\n" + "\n".join(
            m["content"] for m in messages
            if isinstance(m, dict) and isinstance(m.get("content"), str)))
        if all(w in text for w in words):
            out.append(_summary((cid, title, created, updated, len(messages), rev)))
            if len(out) >= limit:
                break
    return out


def usage(owner: str) -> dict:
    def q(c):
        n, = c.execute("SELECT count(*) FROM conversations WHERE owner = ?",
                       (owner,)).fetchone()
        return {"conversations": n, "bytes": _used(c, owner),
                "max_bytes": MAX_TOTAL_BYTES}
    return _run(q)


def _storable(text: str) -> str:
    """`text` sans moitié d'emoji : la page coupe ses textes (titre, aperçu
    d'un résultat) sans regarder où, et SQLite ne garde que de l'UTF-8."""
    return text.encode("utf-8", "replace").decode("utf-8")


def save(owner: str, cid: str, doc, base: int | None = None) -> int:
    """Crée ou remplace la conversation `cid` → sa nouvelle révision ;
    efface ses images que le document ne cite plus (passé ORPHAN_GRACE).
    `base` : la révision sur laquelle s'appuie la page — une autre en base
    lève Conflict ; None, pas de contrôle (une page d'avant)."""
    _check_id(cid)
    if not isinstance(doc, dict) or doc.get("id") != cid:
        raise HistoryError("document attendu, d'`id` égal à celui de l'adresse")
    doc.pop("rev", None)             # tenue par le proxy, pas par le document
    if doc.get("incognito"):
        raise HistoryError("une conversation incognito n'est pas gardée")
    text = _storable(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    size = len(text.encode("utf-8"))
    if size > MAX_DOC_BYTES:
        raise HistoryError(f"conversation trop grande ({size} octets, "
                           f"{MAX_DOC_BYTES} au plus)", 413)
    title = _storable(str(doc.get("title") or ""))[:MAX_TITLE]
    now = time.time()
    created = stamp(doc.get("created"), now)
    updated = stamp(doc.get("updated"), now)
    cited = set(_CITED.findall(text))

    def q(c):
        old = c.execute("SELECT length(doc), rev FROM conversations WHERE owner = ? "
                        "AND id = ?", (owner, cid)).fetchone()
        current = old[1] if old else 0
        if base is not None and base != current:
            raise Conflict(current)
        check_room(c, owner, size - (old[0] if old else 0))
        rev = current + 1
        c.execute("INSERT INTO conversations (owner, id, title, created, updated, doc, rev) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (owner, id) DO UPDATE SET "
                  "title = excluded.title, updated = excluded.updated, doc = excluded.doc, "
                  "rev = excluded.rev",
                  (owner, cid, title, created, updated, text, rev))
        shared = c.execute("SELECT assets FROM shares WHERE owner = ? AND conversation = ?",
                           (owner, cid)).fetchone()
        if shared:                   # la copie partagée les montre encore
            cited.update(json.loads(shared[0]))
        stale = [aid for aid, in c.execute(
            "SELECT id FROM assets WHERE owner = ? AND conversation = ? AND created < ?",
            (owner, cid, now - ORPHAN_GRACE)) if aid not in cited]
        c.executemany("DELETE FROM assets WHERE owner = ? AND id = ?",
                      [(owner, aid) for aid in stale])
        if stale:
            _reclaim(c)
        return rev
    return _run(q)


def retitle(owner: str, cid: str, title: str) -> int | None:
    """Le seul titre de la conversation changé, sur sa dernière révision
    (rien d'autre du document) → sa nouvelle révision ; None si inconnue.
    Permis pendant une tâche longue : celle-ci relit la conversation avant
    chaque écriture (webhook_turn)."""
    _check_id(cid)
    title = _storable(str(title)).strip()[:MAX_TITLE].rstrip()
    if not title:
        raise HistoryError("titre vide")

    def q(c):
        row = c.execute("SELECT doc, rev FROM conversations WHERE owner = ? AND id = ?",
                        (owner, cid)).fetchone()
        if not row:
            return None
        try:
            doc = json.loads(row[0])
        except ValueError:
            return None
        if not isinstance(doc, dict):
            return None
        doc["title"] = title
        c.execute("UPDATE conversations SET title = ?, doc = ?, rev = ? "
                  "WHERE owner = ? AND id = ?",
                  (title, json.dumps(doc, ensure_ascii=False, separators=(",", ":")),
                   row[1] + 1, owner, cid))
        return row[1] + 1
    return _run(q)


def stamp(value, default: float) -> float:
    """Une date de la page (millisecondes) → secondes."""
    try:
        return float(value) / 1000.0
    except (TypeError, ValueError):
        return default


def delete(owner: str, cid: str) -> int:
    """Supprime la conversation, ses images et son partage ; 0 si elle
    n'existait pas."""
    _check_id(cid)

    def q(c):
        n = c.execute("DELETE FROM conversations WHERE owner = ? AND id = ?",
                      (owner, cid)).rowcount
        for table in ("assets", "shares"):
            c.execute(f"DELETE FROM {table} WHERE owner = ? AND conversation = ?",
                      (owner, cid))
        _reclaim(c)
        return n
    return _run(q)


def add_asset(owner: str, cid: str, name: str, data: bytes,
              produced: bool = False) -> dict:
    """Garde une image (ou l'audio d'une réponse lue à voix haute) de la
    conversation `cid` (qui peut ne pas encore exister : le document suit)
    → {id, url, type, size}. `produced` : un fichier produit par un outil,
    ou joint pour eux, de tout type ; ni image ni audio, il est gardé en
    application/octet-stream."""
    _check_id(cid)
    kind = files.sniff(data) or files.sniff_audio(data)
    if kind is None and produced:
        kind = DOWNLOAD
    if kind is None:
        raise HistoryError("seules les images PNG, JPEG, GIF et WebP, et l'audio WAV, "
                           "MP3, Ogg et FLAC sont gardés")
    if len(data) > MAX_ASSET_BYTES:
        raise HistoryError(f"fichier trop grand ({len(data)} octets, "
                           f"{MAX_ASSET_BYTES} au plus)", 413)
    aid = secrets.token_urlsafe(18)

    def q(c):
        check_room(c, owner, len(data))
        c.execute("INSERT INTO assets (owner, id, conversation, type, name, data, created) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (owner, aid, cid, kind, files.safe_name(name or "image"), data, time.time()))
    _run(q)
    return {"id": aid, "url": ASSET_PATH + aid, "type": kind, "size": len(data)}


def asset(owner: str, aid: str) -> tuple[str, str, bytes] | None:
    """(type, nom, octets) d'une image, d'un audio ou d'un fichier du
    compte ; None sinon. Le type est celui reconnu à l'envoi : DOWNLOAD
    pour un fichier à télécharger."""
    if not isinstance(aid, str) or not _ID.match(aid):
        return None
    return _run(lambda c: c.execute(
        "SELECT type, name, data FROM assets WHERE owner = ? AND id = ?",
        (owner, aid)).fetchone())
