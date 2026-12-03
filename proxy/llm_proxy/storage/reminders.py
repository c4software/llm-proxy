"""
Les RAPPELS d'un compte : des tâches que le modèle (l'outil `reminder`,
tools/reminder.py) programme pour plus tard, une fois ou selon un cron, et
que le proxy mène lui-même, sans navigateur (ui/reminder_turn.py). Le
compte les voit, les suspend et les supprime dans Configuration → Rappels.

Un rappel garde QUI l'a créé (le compte, l'api_key_id) et ce qu'il pourra
faire à son heure, figé à la création : son modèle, ses types d'outils
hébergés (`tools`, None = ceux de la conversation où il répond) et les
droits d'outils de la clé (`rights`, None = tous). Il répond dans la
conversation où il a été créé (`origin`), ou dans la sienne
(`conversation`, créée au premier passage) si `origin` est «». Son `next`
est le prochain déclenchement (s, UTC), NULL quand il est suspendu.

  create(owner, fields)        → le rappel ; OwnedError si refusé
  list_for(owner), get(owner, id), delete(owner, id)
  pause(owner, id, on)         un récurrent suspendu ou repris
  due(now)                     les rappels arrivés à échéance, RÉCLAMÉS :
                               leur `next` avance dans la même transaction
                               (les occurrences manquées n'en font qu'une)
  soonest()                    le prochain `next`, ou None
  reserve(owner, now, limit)   un déclenchement compté au plafond des
                               dernières 24 h, s'il y a la place
  done(owner, r, error, now, ran)
                               l'issue d'un déclenchement
  set_conversation(owner, id, cid)

Les refus de create sont en anglais (ils vont au modèle, l'outil
`reminder`) ; ceux de pause en français (la page).

Même base que l'historique (conversations.db, sauvegardée avec lui).
"""

import json
import time
import uuid

from ..core import config, cron
from . import conversations, owned

MAX_PER_USER = config.integer("tools.reminder.max_per_user", 20, 1)
# Entre deux déclenchements d'un rappel récurrent (min), au moins.
MIN_INTERVAL = config.integer("tools.reminder.min_interval_minutes", 15, 1)
# Durée de vie d'un rappel récurrent (jours) ; un ponctuel, pas plus loin.
EXPIRE_DAYS = config.integer("tools.reminder.expire_days", 30, 1)
# Déclenchements ratés d'affilée avant suspension.
MAX_FAILURES = config.integer("tools.reminder.max_failures", 3, 1)
# Retard toléré (min) : au-delà (proxy arrêté à l'heure dite), l'occurrence
# est sautée, notée, et non rattrapée.
# Au moins 1 : la boucle (ui/reminder_turn.py) part quelques secondes
# après l'heure dite.
GRACE = config.integer("tools.reminder.grace_minutes", 60, 1)
TIMEZONE = config.text("tools.reminder.timezone", "UTC")
cron.zone(TIMEZONE)             # un fuseau inconnu arrête le démarrage
MAX_PROMPT = 4000
MAX_TOOLS = 40
DAY = 86_400.0

_COLS = ("id, name, prompt, model, tools, rights, account, api_key_id, cron, tz, "
         "next, expires, conversation, reply, created, last_run, runs, failures, last_error, "
         "origin")

ReminderError = owned.OwnedError


def _tables(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS reminders (
        owner TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL,
        prompt TEXT NOT NULL, model TEXT NOT NULL, tools TEXT NOT NULL,
        rights TEXT, account INTEGER, api_key_id TEXT NOT NULL,
        cron TEXT NOT NULL, tz TEXT NOT NULL, next REAL, expires REAL,
        conversation TEXT NOT NULL DEFAULT '', reply TEXT NOT NULL DEFAULT '',
        created REAL NOT NULL, last_run REAL, runs INTEGER NOT NULL DEFAULT 0,
        failures INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (owner, id))""")
    owned.add_columns(c, "reminders", {"origin": "TEXT NOT NULL DEFAULT ''"})
    c.execute("CREATE INDEX IF NOT EXISTS reminders_next ON reminders (next)")
    c.execute("""CREATE TABLE IF NOT EXISTS reminder_runs (
        owner TEXT NOT NULL, at REAL NOT NULL)""")
    c.execute("CREATE INDEX IF NOT EXISTS reminder_runs_owner ON reminder_runs (owner, at)")


_run = owned.runner(_tables)


def _meta(row) -> dict:
    (rid, name, prompt, model, tools, rights, account, api_key_id, expr, tz,
     nxt, expires, conv, reply, created, last_run, runs, failures, last_error, origin) = row
    return {"id": rid, "name": name, "prompt": prompt, "model": model,
            "tools": json.loads(tools),
            "rights": None if rights is None else json.loads(rights),
            "account": account, "api_key_id": api_key_id, "cron": expr, "tz": tz,
            "next": nxt, "expires": expires, "paused": nxt is None,
            "conversation": conv, "reply": reply, "created": created,
            "last_run": last_run, "runs": runs, "failures": failures,
            "last_error": last_error, "origin": origin}


def public(r: dict) -> dict:
    """Ce que la page en montre : ni la clé ni les droits ; les dates en
    secondes (owned.seconds)."""
    return {k: (owned.seconds(v) if k in ("next", "expires", "created", "last_run") else v)
            for k, v in r.items() if k not in ("api_key_id", "rights", "account")}


def _check_id(rid) -> str:
    return owned.check_id(rid, "rappel")


def _upcoming(expr: str, tz: str, after: float) -> float | None:
    return cron.parse(expr).next(after, cron.zone(tz))


def schedule(fields: dict, now: float) -> tuple[str, str, float, float | None]:
    """(cron, fuseau, premier déclenchement, échéance) d'après `cron`, `at`
    (s) ou `delay` (s) — un et un seul. Lève OwnedError."""
    tz = str(fields.get("tz") or TIMEZONE)
    try:
        cron.zone(tz)
        given = [k for k in ("cron", "at", "delay") if fields.get(k) not in (None, "")]
        if len(given) != 1:
            raise ReminderError("exactly one schedule expected: `cron`, `at` or `delay_minutes`")
        expires = now + EXPIRE_DAYS * DAY
        if given == ["cron"]:
            expr = " ".join(str(fields["cron"]).split())
            first = _upcoming(expr, tz, now)
            if first is None or first > expires:
                raise ReminderError(f"this cron never runs in the next {EXPIRE_DAYS} days")
            # Tous les écarts jusqu'à l'expiration (un écart court peut ne
            # venir qu'au bout du mois).
            t = first
            for n in cron.parse(expr).occurrences(first, cron.zone(tz)):
                if n > expires:
                    break
                if n - t < MIN_INTERVAL * 60:
                    raise ReminderError(f"at most one run every {MIN_INTERVAL} minutes")
                t = n
            return expr, tz, first, expires
        at = now + float(fields["delay"]) if given == ["delay"] else float(fields["at"])
    except cron.CronError as exc:
        raise ReminderError(str(exc))
    except (TypeError, ValueError):
        raise ReminderError("unreadable schedule")
    if not now + 60 <= at <= expires:
        raise ReminderError(f"the run must be between 1 minute and {EXPIRE_DAYS} days from now")
    return "", tz, at, None


def create(owner: str, fields: dict, now: float | None = None) -> dict:
    """`fields` : name, prompt, model, tools (types), rights, account,
    api_key_id, reply (un sortant), et l'échéance (schedule). BLOQUANT."""
    now = time.time() if now is None else now
    name = owned.name(fields.get("name"))
    prompt = str(fields.get("prompt") or "").strip()
    if not prompt or len(prompt) > MAX_PROMPT:
        raise ReminderError(f"`prompt` of 1 to {MAX_PROMPT} characters expected")
    model = str(fields.get("model") or "").strip()
    if not model:
        raise ReminderError("no model")
    tools = fields.get("tools")
    if tools is not None and (not isinstance(tools, list) or len(tools) > MAX_TOOLS
                              or not all(isinstance(t, str) and 0 < len(t) <= 100 for t in tools)):
        raise ReminderError("`tools` must be a list of hosted tool types")
    origin = str(fields.get("origin") or "")
    if origin:
        conversations.check_id(origin)
    rights = fields.get("rights")
    expr, tz, first, expires = schedule(fields, now)
    rid = uuid.uuid4().hex[:16]

    def q(c):
        owned.room(c, "reminders", owner, MAX_PER_USER, "rappels")
        if owned.taken(c, "reminders", owner, name):
            raise ReminderError(f"a reminder is already named {name!r}", 409)
        c.execute(f"INSERT INTO reminders (owner, {_COLS}) VALUES "
                  "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, NULL, 0, 0, '', ?)",
                  (owner, rid, name, prompt, model,
                   json.dumps(None if tools is None else sorted(set(tools))),
                   None if rights is None else json.dumps(sorted(rights)),
                   fields.get("account"), str(fields.get("api_key_id") or owner),
                   expr, tz, first, expires, str(fields.get("reply") or ""), now, origin))
        return _one(c, owner, rid)
    return _run(q)


def _one(c, owner: str, rid: str) -> dict | None:
    row = c.execute(f"SELECT {_COLS} FROM reminders WHERE owner = ? AND id = ?",
                    (owner, rid)).fetchone()
    return _meta(row) if row else None


def list_for(owner: str) -> list[dict]:
    return _run(lambda c: [_meta(r) for r in c.execute(
        f"SELECT {_COLS} FROM reminders WHERE owner = ? ORDER BY created", (owner,))])


def get(owner: str, rid) -> dict | None:
    rid = _check_id(rid)
    return _run(lambda c: _one(c, owner, rid))


def delete(owner: str, rid) -> bool:
    rid = _check_id(rid)
    return _run(lambda c: c.execute("DELETE FROM reminders WHERE owner = ? AND id = ?",
                                    (owner, rid)).rowcount > 0)


def pause(owner: str, rid, paused: bool, now: float | None = None) -> dict | None:
    """Un rappel RÉCURRENT suspendu (plus de `next`) ou repris (le prochain
    déclenchement après maintenant ; 409 s'il a expiré). Les échecs
    d'affilée repartent de zéro. Un ponctuel ne se suspend pas (409)."""
    rid, now = _check_id(rid), time.time() if now is None else now

    def q(c):
        r = _one(c, owner, rid)
        if r is None:
            return None
        if not r["cron"]:
            raise ReminderError("un rappel ponctuel ne se suspend pas : le supprimer", 409)
        nxt = None
        if not paused:
            try:
                nxt = _upcoming(r["cron"], r["tz"], now)
            except cron.CronError as exc:     # un fuseau disparu du système
                raise ReminderError(str(exc), 409)
            if nxt is None or nxt > r["expires"]:
                raise ReminderError("ce rappel a expiré", 409)
        c.execute("UPDATE reminders SET next = ?, failures = 0 WHERE owner = ? AND id = ?",
                  (nxt, owner, rid))
        return _one(c, owner, rid)
    return _run(q)


def due(now: float) -> list[tuple[dict, bool]]:
    """Les rappels arrivés à échéance → [(rappel, à mener)], RÉCLAMÉS : un
    ponctuel n'a plus de `next` ; un récurrent passe à l'occurrence qui suit
    MAINTENANT (les manquées n'en font qu'une), ou n'en a plus s'il a
    expiré. « À mener » est faux pour une occurrence en retard de plus de
    GRACE minutes. BLOQUANT."""
    def q(c):
        rows = [(row[0], _meta(row[1:])) for row in c.execute(
            f"SELECT owner, {_COLS} FROM reminders WHERE next IS NOT NULL AND next <= ?",
            (now,)).fetchall()]
        out = []
        for owner, r in rows:
            nxt = None
            try:
                if r["cron"]:
                    nxt = _upcoming(r["cron"], r["tz"], now)
                    if nxt is not None and nxt > r["expires"]:
                        nxt = None
            except cron.CronError as exc:     # un fuseau disparu : celui-là seul
                c.execute("UPDATE reminders SET next = NULL, last_error = ? "
                          "WHERE owner = ? AND id = ?", (str(exc), owner, r["id"]))
                continue
            c.execute("UPDATE reminders SET next = ? WHERE owner = ? AND id = ?",
                      (nxt, owner, r["id"]))
            out.append(({**r, "owner": owner, "last": nxt is None},
                        now - r["next"] <= GRACE * 60))
        return out
    return _run(q)


def soonest() -> float | None:
    return _run(lambda c: c.execute(
        "SELECT min(next) FROM reminders WHERE next IS NOT NULL").fetchone()[0])


def reserve(owner: str, now: float, limit: int) -> bool:
    """Un déclenchement compté au plafond du compte (`limit` sur 24 h),
    dans la même transaction que le comptage : deux tours simultanés ne
    passent pas tous deux sur la dernière place. BLOQUANT."""
    def q(c):
        c.execute("DELETE FROM reminder_runs WHERE at < ?", (now - DAY,))
        if c.execute("SELECT count(*) FROM reminder_runs WHERE owner = ?",
                     (owner,)).fetchone()[0] >= limit:
            return False
        c.execute("INSERT INTO reminder_runs (owner, at) VALUES (?, ?)", (owner, now))
        return True
    return _run(q)


def done(owner: str, r: dict, error: str, now: float, ran: bool = True) -> None:
    """L'issue d'un déclenchement. `ran` : le modèle a été appelé. Réussi,
    un ponctuel ou un récurrent à sa dernière occurrence disparaît ; raté,
    il reste, sans prochain déclenchement, avec son erreur. Raté
    MAX_FAILURES fois d'affilée, un récurrent est suspendu. BLOQUANT."""
    def q(c):
        if not error and r["last"]:
            c.execute("DELETE FROM reminders WHERE owner = ? AND id = ?", (owner, r["id"]))
            return
        c.execute("""UPDATE reminders SET last_run = ?, runs = runs + ?, last_error = ?,
                     failures = CASE WHEN ? = '' THEN 0 ELSE failures + 1 END
                     WHERE owner = ? AND id = ?""",
                  (now, int(ran), error, error, owner, r["id"]))
        c.execute("UPDATE reminders SET next = NULL WHERE owner = ? AND id = ? AND failures >= ?",
                  (owner, r["id"], MAX_FAILURES))
    _run(q)


def set_conversation(owner: str, rid: str, cid: str) -> None:
    conversations.check_id(cid)
    _run(lambda c: c.execute("UPDATE reminders SET conversation = ? WHERE owner = ? AND id = ?",
                             (cid, owner, rid)))
