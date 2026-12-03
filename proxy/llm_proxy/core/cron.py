"""
Les expressions CRON à cinq champs (minute, heure, jour du mois, mois,
jour de la semaine), lues dans un FUSEAU IANA : `0 9 * * 1-5` à
« Europe/Paris », c'est 9 h à Paris, été comme hiver.

  parse(expr)              → Cron ; lève CronError (expression illisible)
  Cron.occurrences(after, tz)
                           les déclenchements STRICTEMENT après `after`
                           (horodatage, s), dans l'ordre, sur 5 ans au plus
  Cron.next(after, tz)     le premier d'entre eux, ou None (un 31 février)
  zone(name)               le fuseau, ou CronError

Les messages de CronError sont en anglais : ils vont au modèle (l'outil
`reminder`).

Chaque champ : `*`, un nombre, un intervalle `a-b`, un pas `*/n`, `a/n`
ou `a-b/n`, ou une liste de ceux-là séparés par des virgules. Le jour de la
semaine va de 0 (dimanche) à 7 (dimanche aussi). Comme cron (vixie,
cronie) : quand le jour du mois ET le jour de la semaine sont restreints,
l'un OU l'autre suffit ; un champ qui commence par `*` (`*/2` compris)
n'est pas restreint.
Pas de noms (`MON`, `JAN`), pas de `L`, `W` ni `#`.

Le changement d'heure : une heure qui n'existe pas ce jour-là (le saut de
printemps) est sautée ; une heure qui existe deux fois (l'automne) ne
déclenche qu'une fois, à la première.
"""

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# (nom, plus petit, plus grand)
FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day of month", 1, 31),
          ("month", 1, 12), ("day of week", 0, 7))
HORIZON_DAYS = 5 * 366


class CronError(ValueError):
    """Une expression ou un fuseau illisible ; le message dit pourquoi."""


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError):
        raise CronError(f"unknown time zone {name!r} (an IANA name, e.g. \"Europe/Paris\")")


def _field(text: str, name: str, low: int, high: int) -> frozenset[int]:
    out: set[int] = set()
    for part in text.split(","):
        rng, slash, step = part.partition("/")
        try:
            every = int(step) if slash else 1
            if rng == "*":
                a, b = low, high
            elif "-" in rng:
                a, b = (int(x) for x in rng.split("-", 1))
            else:                   # `5/15` : de 5 à la fin, par 15
                a = int(rng)
                b = high if slash else a
        except ValueError:
            raise CronError(f"{name}: cannot read {part!r}")
        if every < 1 or not low <= a <= b <= high:
            raise CronError(f"{name}: {part!r} outside {low}-{high}")
        out.update(range(a, b + 1, every))
    return frozenset(out)


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]        # 0 = dimanche … 6
    any_day: bool                   # jour du mois non restreint (`*…`)
    any_weekday: bool               # jour de la semaine non restreint

    def _day(self, d: dt.date) -> bool:
        if d.month not in self.months:
            return False
        dom = d.day in self.days
        dow = (d.isoweekday() % 7) in self.weekdays
        if self.any_day or self.any_weekday:
            return dom and dow
        return dom or dow

    def next(self, after: float, tz: ZoneInfo) -> float | None:
        return next(self.occurrences(after, tz), None)

    def occurrences(self, after: float, tz: ZoneInfo) -> Iterator[float]:
        day = dt.datetime.fromtimestamp(after, tz).date()
        for _ in range(HORIZON_DAYS):
            if self._day(day):
                for h in sorted(self.hours):
                    for m in sorted(self.minutes):
                        local = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
                        ts = local.timestamp()
                        # Une heure du saut de printemps n'existe pas : son
                        # aller-retour par UTC ne la rend pas.
                        if dt.datetime.fromtimestamp(ts, tz).replace(tzinfo=None) \
                                != local.replace(tzinfo=None):
                            continue
                        if ts > after:
                            yield ts
            day += dt.timedelta(days=1)


def parse(expr: str) -> Cron:
    parts = str(expr or "").split()
    if len(parts) != 5:
        raise CronError("5 fields expected: minute hour day-of-month month day-of-week")
    minutes, hours, days, months, weekdays = (
        _field(p, *f) for p, f in zip(parts, FIELDS))
    return Cron(minutes, hours, days, months,
                frozenset(d % 7 for d in weekdays),
                parts[2].startswith("*"), parts[4].startswith("*"))
