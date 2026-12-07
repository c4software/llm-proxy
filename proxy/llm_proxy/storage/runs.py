"""
Les COURSES du chat de la page qu'aucun lecteur n'a lues jusqu'au bout
(ui/run_routes.py) : la réponse que le proxy a menée à son terme, ou
arrêtée faute de lecteur, pendant que la page était fermée ou coupée du
réseau. Rangée ici, par compte, dans conversations.db,
jusqu'à ce que la page la relise en rouvrant la conversation ; la page
reste seule à écrire la conversation.

  chat_runs   une ligne par course : son compte, son identifiant (tiré par
              la page), la conversation et le message qu'elle écrit, ses
              événements SSE numérotés à partir de `first`

Bornes : KEEP_RUNS courses par compte (les plus anciennes sortent),
KEEP_SECONDS de garde (purge, appelée par le balayage des courses).
Jamais pour une conversation incognito : run_routes n'appelle pas keep.
"""

import json
import time

from . import owned

# Courses gardées par compte, et leur durée de garde (s).
KEEP_RUNS = 20
KEEP_SECONDS = 7 * 86400


def _setup(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS chat_runs (
        owner TEXT NOT NULL, id TEXT NOT NULL, conversation TEXT NOT NULL,
        message TEXT NOT NULL, first INTEGER NOT NULL, events TEXT NOT NULL,
        created REAL NOT NULL, PRIMARY KEY (owner, id))""")


_run = owned.runner(_setup)


def keep(owner: str, rid: str, conversation: str, message: str,
         first: int, events: list[bytes]) -> None:
    """Range une course finie (ses événements depuis le numéro `first`) ;
    au-delà de KEEP_RUNS pour le compte, les plus anciennes sortent."""
    text = json.dumps([e.decode("utf-8", "replace") for e in events])

    def q(c):
        c.execute("INSERT OR REPLACE INTO chat_runs (owner, id, conversation, message, "
                  "first, events, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (owner, rid, conversation, message, first, text, time.time()))
        c.execute("DELETE FROM chat_runs WHERE owner = ? AND id NOT IN (SELECT id FROM "
                  "chat_runs WHERE owner = ? ORDER BY created DESC LIMIT ?)",
                  (owner, owner, KEEP_RUNS))
    _run(q)


def get(owner: str, rid: str) -> tuple[int, list[bytes]] | None:
    """(first, événements) d'une course rangée du compte ; None sinon."""
    row = _run(lambda c: c.execute(
        "SELECT first, events FROM chat_runs WHERE owner = ? AND id = ?",
        (owner, rid)).fetchone())
    if row is None:
        return None
    return row[0], [e.encode() for e in json.loads(row[1])]


def exists(owner: str, rid: str) -> bool:
    return _run(lambda c: c.execute(
        "SELECT 1 FROM chat_runs WHERE owner = ? AND id = ?", (owner, rid)).fetchone()) is not None


def purge() -> int:
    """Oublie les courses rangées depuis plus de KEEP_SECONDS → leur nombre."""
    return _run(lambda c: c.execute(
        "DELETE FROM chat_runs WHERE created < ?",
        (time.time() - KEEP_SECONDS,)).rowcount)


def forget(owner: str, conversation: str) -> None:
    """Une conversation supprimée : ses courses rangées aussi."""
    _run(lambda c: c.execute("DELETE FROM chat_runs WHERE owner = ? AND conversation = ?",
                             (owner, conversation)))

