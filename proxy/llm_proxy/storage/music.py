"""
La BIBLIOTHÈQUE de l'onglet Musique : les morceaux générés, gardés en base
et liés au COMPTE connecté (auth.ui_client), comme l'historique du chat.
Chacun : son MP3, et de quoi le refaire (style, paroles, durée demandée,
graine, partition) — « Régénérer » repart de la même entrée avec une autre
graine, « Partition » rejoue la sienne, modifiée.

Même base que l'historique (conversations.db : sauvegardée avec lui,
backup.py), sa table à part, et les règles communes des magasins par
compte (owned.py : identifiants, noms, erreurs). Bornée par compte en
octets ([music].library_max_bytes) : une génération qui ne tiendrait pas
est refusée avant d'occuper le GPU (`room`), et l'enregistrement
revérifie (OwnedError 413).
"""

import secrets
import time

from ..core import config
from . import conversations, files, owned

MAX_LIBRARY_BYTES = config.integer("music.library_max_bytes", 200_000_000)
# Le titre d'un morceau : un nom affiché (owned.name), à sa borne.
MAX_TITLE = owned.MAX_NAME
# Ce qu'un morceau occupe, en octets : son MP3 et sa partition.
_SIZE = "length(mp3) + length(CAST(score AS BLOB))"
_FIELDS = f"id, title, prompt, lyrics, duration, seconds, seed, created, score, {_SIZE}"


def _table(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS music_tracks (
        owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
        prompt TEXT NOT NULL, lyrics TEXT NOT NULL, duration INTEGER NOT NULL,
        seconds REAL NOT NULL, seed INTEGER NOT NULL, created REAL NOT NULL,
        mp3 BLOB NOT NULL, PRIMARY KEY (owner, id))""")
    # Une base d'avant les partitions : la colonne, vide (rien à modifier).
    owned.add_columns(c, "music_tracks", {"score": "TEXT NOT NULL DEFAULT ''"})


_run = owned.runner(_table)


def _meta(row) -> dict:
    tid, title, prompt, lyrics, duration, seconds, seed, created, score, size = row
    # Les dates de la page : des millisecondes.
    return {"id": tid, "title": title, "prompt": prompt, "lyrics": lyrics,
            "duration": duration, "seconds": seconds, "seed": seed,
            "created": round(created * 1000), "score": score, "size": size}


def _used(c, owner: str) -> int:
    n, = c.execute(f"SELECT coalesce(sum({_SIZE}), 0) FROM music_tracks "
                   "WHERE owner = ?", (owner,)).fetchone()
    return n


def used(owner: str) -> int:
    """Les octets que les morceaux du compte occupent."""
    return _run(lambda c: _used(c, owner))


def room(owner: str) -> bool:
    """Le compte a-t-il encore de la place ? Demandé avant une génération."""
    return used(owner) < MAX_LIBRARY_BYTES


def list_all(owner: str) -> list[dict]:
    """Les morceaux du compte, sans leur audio, le plus récent d'abord."""
    rows = _run(lambda c: c.execute(
        f"SELECT {_FIELDS} FROM music_tracks WHERE owner = ? "
        f"ORDER BY created DESC, id", (owner,)).fetchall())
    return [_meta(r) for r in rows]


def add(owner: str, title: str, prompt: str, lyrics: str, duration: int,
        seconds: float, seed: int, score: str, mp3: bytes) -> dict:
    """Garde un morceau généré → ses métadonnées. OwnedError 413 si le
    compte n'a plus la place."""
    if files.sniff_audio(mp3) != "audio/mpeg":
        raise owned.OwnedError("le morceau doit être un MP3")
    tid = secrets.token_urlsafe(12)
    title = owned.name(title)

    def q(c):
        if _used(c, owner) + len(mp3) + len(score.encode()) > MAX_LIBRARY_BYTES:
            raise owned.OwnedError(
                f"bibliothèque pleine ({MAX_LIBRARY_BYTES} octets au plus) : "
                f"supprimez des morceaux", 413)
        c.execute("INSERT INTO music_tracks (owner, id, title, prompt, lyrics, "
                  "duration, seconds, seed, created, score, mp3) VALUES "
                  "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (owner, tid, title, prompt, lyrics, duration, seconds, seed,
                   time.time(), score, mp3))
        return c.execute(f"SELECT {_FIELDS} FROM music_tracks WHERE owner = ? "
                         f"AND id = ?", (owner, tid)).fetchone()
    return _meta(_run(q))


def audio(owner: str, tid: str) -> tuple[str, bytes] | None:
    """(titre, MP3) d'un morceau du compte ; None sinon."""
    if not conversations.valid_id(tid):
        return None
    row = _run(lambda c: c.execute(
        "SELECT title, mp3 FROM music_tracks WHERE owner = ? AND id = ?",
        (owner, tid)).fetchone())
    return (row[0], row[1]) if row else None


def delete(owner: str, tid: str) -> int:
    owned.check_id(tid, "morceau")

    def q(c):
        n = c.execute("DELETE FROM music_tracks WHERE owner = ? AND id = ?",
                      (owner, tid)).rowcount
        conversations.reclaim(c)
        return n
    return _run(q)
