"""
L'activité EN DIRECT du proxy, en mémoire (par processus) : les requêtes
relayées en cours, et celles finies depuis WINDOW secondes. Jamais de
contenu : qui (le client et le compte), d'où (stats.SOURCE), quel modèle,
quel backend, depuis quand, combien de jetons, quel statut.

  begin(call)   la requête relayée commence (relaying.Call) ; une requête
                dont l'objet disparaît sans `end` (une panne) sort seule
  end(call, status, tokens)
                elle est finie : elle passe dans la fenêtre glissante
  running()     les requêtes en cours
  recent(now)   celles finies depuis WINDOW secondes (horloge monotone :
                `now` vient de time.monotonic())

Le redémarrage du proxy vide tout : l'historique est dans les statistiques.
Seules les requêtes RELAYÉES (relaying.Call) y passent : pas les appels
directs d'un outil ou de la musique à leur backend. Un verrou : la page
lit depuis un fil (asyncio.to_thread), la boucle écrit.
"""

import threading
import time
import weakref
from collections import deque
from dataclasses import dataclass

from ..access import fairshare
from ..storage import stats

WINDOW = 15 * 60              # s : la fenêtre glissante des requêtes finies
MAX_RECENT = 20_000           # requêtes finies gardées au plus dans la fenêtre


@dataclass(frozen=True, slots=True)
class Entry:
    """Une requête. `client` : le condensé du client (fairshare.CLIENT), «»
    pour un proxy ouvert ; `account` : l'id du compte OIDC, None sans."""
    started: float
    client: str
    account: int | None
    source: str
    model: str
    backend: str


@dataclass(frozen=True, slots=True)
class Done:
    entry: Entry
    ended: float
    status: int
    tokens: int


_running: "weakref.WeakKeyDictionary[object, Entry]" = weakref.WeakKeyDictionary()
_recent: deque[Done] = deque(maxlen=MAX_RECENT)
_lock = threading.Lock()


def begin(call, model: str, backend: str) -> None:
    entry = Entry(time.monotonic(), fairshare.CLIENT.get() or "", fairshare.ACCOUNT.get(),
                  stats.SOURCE.get(), model, backend)
    with _lock:
        _running[call] = entry


def end(call, status: int, tokens: int) -> None:
    with _lock:
        entry = _running.pop(call, None)
        if entry is not None:
            _recent.append(Done(entry, time.monotonic(), int(status), max(int(tokens), 0)))


def running() -> list[Entry]:
    with _lock:
        return list(_running.values())


def recent(now: float | None = None) -> list[Done]:
    """Les requêtes finies depuis WINDOW s ; les plus vieilles sont oubliées."""
    since = (time.monotonic() if now is None else now) - WINDOW
    with _lock:
        while _recent and _recent[0].ended < since:
            _recent.popleft()
        return list(_recent)


def clear() -> None:
    """Pour les tests : rien en cours, rien de récent."""
    with _lock:
        _running.clear()
        _recent.clear()
