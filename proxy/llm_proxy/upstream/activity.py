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
  Pace(call)    la vitesse d'un tour upstream, lue dans ses octets (feed)
                puis retenue (end)
  speeds(now)   les vitesses de la fenêtre, par modèle et par minute
  recent(now)   celles finies depuis WINDOW secondes (horloge monotone :
                `now` vient de time.monotonic())

Le redémarrage du proxy vide tout : l'historique est dans les statistiques.
Seules les requêtes RELAYÉES (relaying.Call) y passent : pas les appels
directs d'un outil ou de la musique à leur backend. Un verrou : la page
lit depuis un fil (asyncio.to_thread), la boucle écrit.
"""

import json
import re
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


@dataclass(frozen=True, slots=True)
class Phase:
    """Un travail mesuré : `tokens` lus ou générés, de `start` à `end`."""
    client: str
    model: str
    kind: str                 # «prefill» ou «generation»
    start: float
    end: float
    tokens: int


# En dessous, la durée mesurée n'est pas celle d'un débit.
MIN_TOKENS = {"prefill": 256, "generation": stats.SPEED_MIN_TOKENS}
_TIMINGS_RE = re.compile(rb'"timings"\s*:\s*(?=\{)')
_DECODER = json.JSONDecoder()

_phases: deque[Phase] = deque(maxlen=2 * MAX_RECENT)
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


class Pace:
    """La vitesse d'un tour upstream : l'objet `timings` que gufo et
    llama.cpp joignent à la fin de leur réponse (sans l'attente en file), à
    défaut la durée du flux, pour la seule génération."""

    def __init__(self, call):
        with _lock:
            self.entry = _running.get(call)
        self.timings: dict = {}
        self._rest = b""

    def feed(self, chunk: bytes) -> None:
        buf = self._rest + chunk
        # Des mesures à chaque morceau (`timings_per_token`) : les dernières,
        # à défaut les précédentes si elles sont encore incomplètes.
        found = [*_TIMINGS_RE.finditer(buf)][-2:]
        self._rest = buf[-16:]                # une clé coupée entre deux morceaux
        for m in reversed(found):
            try:
                self.timings, _ = _DECODER.raw_decode(buf[m.end():].decode(errors="replace"))
                return
            except RecursionError:
                return
            except ValueError:
                if m is found[-1] and len(buf) - m.start() < 1 << 16:
                    self._rest = buf[m.start():]

    def end(self, at: float, tokens: int = 0, seconds: float = 0.0) -> None:
        """Le tour s'est fini à `at` ; `tokens` générés en `seconds`, si le
        backend ne donne pas ses mesures."""
        if self.entry is None:
            return
        t = self.timings
        if seconds < stats.SPEED_MIN_SECONDS:
            tokens = 0
        for kind, n, ms in (
                ("generation", t.get("predicted_n", tokens), t.get("predicted_ms", seconds * 1000)),
                ("prefill", t.get("prompt_n"), t.get("prompt_ms"))):
            # Un backend dit ce qu'il veut : NaN, l'infini, des entiers géants.
            if not isinstance(n, int) or not isinstance(ms, (int, float)) \
                    or not MIN_TOKENS[kind] <= n <= 10**8 or not 1 <= ms <= 86_400_000:
                continue
            with _lock:
                _phases.append(Phase(self.entry.client, self.entry.model, kind,
                                     at - ms / 1000, at, n))
            at -= ms / 1000


def speeds(now: float, client: str | None = None) -> dict[str, dict[str, list[float | None]]]:
    """Par modèle, les tokens par seconde de chaque minute de la fenêtre (la
    dernière est en cours ; None : rien de mesuré), prefill et génération :
    la moyenne des réponses, au temps que chacune y a pris. `client` : les
    siennes seulement."""
    minutes = WINDOW // 60
    first = int(now // 60) - minutes + 1
    with _lock:
        while _phases and _phases[0].end < first * 60:
            _phases.popleft()
        phases = [p for p in _phases if p.end >= first * 60
                  and (client is None or p.client == client)]
    sums: dict = {}
    for p in phases:
        cells = sums.setdefault(p.model, {}).setdefault(p.kind, [[0.0, 0.0] for _ in range(minutes)])
        for i in range(max(int(p.start // 60) - first, 0), min(int(p.end // 60) - first + 1, minutes)):
            begins = (first + i) * 60
            shared = min(p.end, begins + 60) - max(p.start, begins)
            cells[i][0] += p.tokens * shared / (p.end - p.start)
            cells[i][1] += shared
    return {model: {kind: [round(n / s, 1) if s > 0 else None for n, s in cells]
                    for kind, cells in kinds.items()} for model, kinds in sums.items()}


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
        _phases.clear()
        _recent.clear()
