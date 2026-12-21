"""
Les TÂCHES LONGUES d'un compte : une consigne que le proxy mène seul, tour
après tour, dans une conversation de la page, jusqu'à ce que le modèle la
dise finie (l'outil `finish_task`) ou jusqu'à son échéance
(ui/task_turn.py). La page les lance, les suit et les arrête (/ui/tasks).

Une tâche garde QUI l'a lancée (le compte, l'api_key_id) et ce qu'elle
pourra faire, figé au lancement : son modèle, ses types d'outils hébergés
(`tools`, None = ceux de la conversation) et les droits d'outils de la clé
(`rights`, None = tous). `deadline` : son échéance (s, UTC).

  STATUSES                     running, done, incomplete, stopped, failed
  create(owner, fields)        → la tâche ; OwnedError si refusée (429 : trop
                               de tâches en cours pour le compte ; 409 : une
                               tâche court déjà dans la conversation)
  list_for(owner), get(owner, id), running_in(owner, cid)
  running(owner?)              les tâches en cours (de tous, sans `owner`)
  advance(owner, id, nudges)   un tour de plus (et une relance de vérification)
  finish(owner, id, status, error, summary)
                               l'issue, si elle court encore → vrai
  interrupt_running(now)       au DÉMARRAGE, à chaque démarrage : les tâches
                               restées en cours passent « incomplete »
  keep_workspace(owner, cid, data), workspace(owner, cid), workspaces(owner),
  drop_workspace(owner, cid)   l'archive du dossier de travail du bac de la
                               conversation (ui/task_turn.py), la dernière

Les dernières KEEP tâches finies d'un compte sont gardées.
Même base que l'historique (conversations.db, sauvegardée avec lui).
"""

import json
import time
import uuid

from ..core import config
from . import conversations, owned

ENABLED = config.flag("tasks.enabled", False)
MAX_MINUTES = config.integer("tasks.max_minutes", 240, 1)
MAX_RUNNING = config.integer("tasks.max_running_per_account", 1, 1)
# Derniers échanges d'outils rejoués entiers ; les plus anciens le sont
# condensés (chat_api.restore).
FULL_ROUNDS = config.integer("tasks.full_rounds", 2, 0)
MAX_PROMPT = 8000
MAX_TOOLS = 40
KEEP = 50                     # tâches finies gardées par compte

STATUSES = ("running", "done", "incomplete", "stopped", "failed")
RUNNING = "running"
INTERRUPTED = "interrompue : le proxy a redémarré"

_COLS = ("id, conversation, prompt, model, tools, rights, account, api_key_id, "
         "deadline, status, rounds, nudges, created, updated, error, summary")

TaskError = owned.OwnedError


def _tables(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS tasks (
        owner TEXT NOT NULL, id TEXT NOT NULL, conversation TEXT NOT NULL,
        prompt TEXT NOT NULL, model TEXT NOT NULL, tools TEXT NOT NULL,
        rights TEXT, account INTEGER, api_key_id TEXT NOT NULL,
        deadline REAL NOT NULL, status TEXT NOT NULL,
        rounds INTEGER NOT NULL DEFAULT 0, nudges INTEGER NOT NULL DEFAULT 0,
        created REAL NOT NULL, updated REAL NOT NULL,
        error TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (owner, id))""")
    c.execute("CREATE INDEX IF NOT EXISTS tasks_status ON tasks (status)")
    c.execute("""CREATE TABLE IF NOT EXISTS task_workspaces (
        owner TEXT NOT NULL, conversation TEXT NOT NULL, data BLOB NOT NULL,
        created REAL NOT NULL, PRIMARY KEY (owner, conversation))""")


_run = owned.runner(_tables)


def _meta(row) -> dict:
    (tid, cid, prompt, model, tools, rights, account, api_key_id, deadline, status,
     rounds, nudges, created, updated, error, summary) = row
    return {"id": tid, "conversation": cid, "prompt": prompt, "model": model,
            "tools": json.loads(tools),
            "rights": None if rights is None else json.loads(rights),
            "account": account, "api_key_id": api_key_id, "deadline": deadline,
            "status": status, "rounds": rounds, "nudges": nudges, "created": created,
            "updated": updated, "error": error, "summary": summary}


def public(t: dict) -> dict:
    """Ce que la page en montre : ni la clé ni les droits ; les dates en
    secondes (owned.seconds)."""
    return {k: (owned.seconds(v) if k in ("deadline", "created", "updated") else v)
            for k, v in t.items() if k not in ("api_key_id", "rights", "account", "owner")}


def _check_id(tid) -> str:
    return owned.check_id(tid, "tâche")


def create(owner: str, fields: dict, now: float | None = None) -> dict:
    """`fields` : conversation, prompt, model, tools (types, None = ceux de
    la conversation), rights, account, api_key_id, minutes (1 à
    MAX_MINUTES). BLOQUANT."""
    now = time.time() if now is None else now
    cid = conversations.check_id(fields.get("conversation"))
    prompt = str(fields.get("prompt") or "").strip()
    if not prompt or len(prompt) > MAX_PROMPT:
        raise TaskError(f"une consigne de 1 à {MAX_PROMPT} caractères est attendue")
    model = str(fields.get("model") or "").strip()
    if not model:
        raise TaskError("aucun modèle")
    minutes = fields.get("minutes")
    if not isinstance(minutes, int) or isinstance(minutes, bool) \
            or not 1 <= minutes <= MAX_MINUTES:
        raise TaskError(f"une durée de 1 à {MAX_MINUTES} minutes est attendue")
    tools = fields.get("tools")
    if tools is not None and (not isinstance(tools, list) or len(tools) > MAX_TOOLS
                              or not all(isinstance(t, str) and 0 < len(t) <= 100 for t in tools)):
        raise TaskError("`tools` : une liste de types d'outils hébergés")
    rights = fields.get("rights")
    tid = uuid.uuid4().hex[:16]

    def q(c):
        if c.execute("SELECT 1 FROM tasks WHERE owner = ? AND conversation = ? AND status = ?",
                     (owner, cid, RUNNING)).fetchone():
            raise TaskError("une tâche est déjà en cours dans cette conversation", 409)
        n, = c.execute("SELECT count(*) FROM tasks WHERE owner = ? AND status = ?",
                       (owner, RUNNING)).fetchone()
        if n >= MAX_RUNNING:
            raise TaskError(f"{MAX_RUNNING} tâche(s) en cours au plus par compte", 429)
        c.execute(f"INSERT INTO tasks (owner, {_COLS}) VALUES "
                  "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, '', '')",
                  (owner, tid, cid, prompt, model,
                   json.dumps(None if tools is None else sorted(set(tools))),
                   None if rights is None else json.dumps(sorted(rights)),
                   fields.get("account"), str(fields.get("api_key_id") or owner),
                   now + minutes * 60, RUNNING, now, now))
        c.execute("DELETE FROM tasks WHERE owner = ? AND status != ? AND id NOT IN "
                  "(SELECT id FROM tasks WHERE owner = ? AND status != ? "
                  "ORDER BY created DESC LIMIT ?)", (owner, RUNNING, owner, RUNNING, KEEP))
        return _one(c, owner, tid)
    return _run(q)


def _one(c, owner: str, tid: str) -> dict | None:
    row = c.execute(f"SELECT {_COLS} FROM tasks WHERE owner = ? AND id = ?",
                    (owner, tid)).fetchone()
    return {**_meta(row), "owner": owner} if row else None


def list_for(owner: str) -> list[dict]:
    return _run(lambda c: [{**_meta(r), "owner": owner} for r in c.execute(
        f"SELECT {_COLS} FROM tasks WHERE owner = ? ORDER BY created DESC", (owner,))])


def get(owner: str, tid) -> dict | None:
    tid = _check_id(tid)
    return _run(lambda c: _one(c, owner, tid))


def running_in(owner: str, cid: str) -> dict | None:
    """La tâche en cours dans la conversation `cid` du compte, ou None."""
    def q(c):
        row = c.execute(f"SELECT {_COLS} FROM tasks WHERE owner = ? AND conversation = ? "
                        "AND status = ?", (owner, cid, RUNNING)).fetchone()
        return {**_meta(row), "owner": owner} if row else None
    return _run(q)


def running(owner: str | None = None) -> list[dict]:
    """Les tâches en cours du compte, de tous les comptes avec None (la page
    Activité d'un admin)."""
    where, args = ("AND owner = ?", (owner,)) if owner is not None else ("", ())
    return _run(lambda c: [{**_meta(r), "owner": o} for o, *r in c.execute(
        f"SELECT owner, {_COLS} FROM tasks WHERE status = ? {where} ORDER BY created",
        (RUNNING, *args))])


def advance(owner: str, tid: str, nudge: bool = False, now: float | None = None) -> None:
    """Un tour de plus (et, `nudge`, une relance de vérification)."""
    now = time.time() if now is None else now
    _run(lambda c: c.execute(
        "UPDATE tasks SET rounds = rounds + 1, nudges = nudges + ?, updated = ? "
        "WHERE owner = ? AND id = ? AND status = ?", (int(nudge), now, owner, tid, RUNNING)))


def finish(owner: str, tid: str, status: str, error: str = "", summary: str = "",
           now: float | None = None) -> bool:
    """L'issue d'une tâche qui court encore → vrai ; faux si elle était
    déjà finie (arrêtée entre-temps : la première issue reste)."""
    if status not in STATUSES or status == RUNNING:
        raise ValueError(status)
    now = time.time() if now is None else now
    return _run(lambda c: c.execute(
        "UPDATE tasks SET status = ?, error = ?, summary = ?, updated = ? "
        "WHERE owner = ? AND id = ? AND status = ?",
        (status, error, summary, now, owner, tid, RUNNING)).rowcount > 0)


def interrupt_running(now: float | None = None) -> int:
    """Au démarrage : les tâches restées en cours (le proxy s'est arrêté
    pendant elles) passent « incomplete ». → leur nombre."""
    now = time.time() if now is None else now
    return _run(lambda c: c.execute(
        "UPDATE tasks SET status = 'incomplete', error = ?, updated = ? WHERE status = ?",
        (INTERRUPTED, now, RUNNING)).rowcount)


def keep_workspace(owner: str, cid: str, data: bytes, now: float | None = None) -> None:
    """L'archive du dossier de travail de la conversation, à la place de la
    précédente."""
    now = time.time() if now is None else now
    _run(lambda c: c.execute(
        "INSERT OR REPLACE INTO task_workspaces (owner, conversation, data, created) "
        "VALUES (?, ?, ?, ?)", (owner, cid, data, now)))


def workspace(owner: str, cid: str) -> bytes | None:
    """L'archive du dossier de travail de la conversation, ou None."""
    row = _run(lambda c: c.execute(
        "SELECT data FROM task_workspaces WHERE owner = ? AND conversation = ?",
        (owner, cid)).fetchone())
    return bytes(row[0]) if row else None


def workspaces(owner: str) -> dict[str, dict]:
    """Les archives du compte, par conversation : {size, created} (la date
    en secondes, owned.seconds)."""
    return _run(lambda c: {cid: {"size": size, "created": owned.seconds(created)}
                           for cid, size, created in c.execute(
        "SELECT conversation, length(data), created FROM task_workspaces "
        "WHERE owner = ?", (owner,))})


def drop_workspace(owner: str, cid: str) -> None:
    """L'archive de la conversation oubliée (la conversation supprimée)."""
    _run(lambda c: c.execute(
        "DELETE FROM task_workspaces WHERE owner = ? AND conversation = ?", (owner, cid)))
