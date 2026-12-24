"""
Les SOLUTIONS d'un compte : ce qu'un modèle a écrit, par l'outil `solution`
(tools/solution.py), de la façon dont il a résolu un problème — l'énoncé,
les étapes du raisonnement, le résultat —, relu ensuite d'une autre
conversation ou d'un autre client. Le compte les lit et les supprime dans
Connaissances → Solutions.

Les étapes (`steps`) forment un GRAPHE, que la page dessine : chacune a son
texte, sa nature (KINDS) et les étapes dont elle découle (`after`, des
numéros à partir de 1 ; 0 = le problème). `after` ne cite que des étapes
précédentes : pas de cycle possible.

Une solution ne se MODIFIE pas : ce module n'a pas d'opération qui le
fasse. Une correction est une nouvelle solution ; seule la page supprime.

  create(owner, fields)          → la solution ; OwnedError si refusée
  search(owner, query, limit)    (résumés, `limit` au plus ; nombre
                                 trouvé) : celles qui contiennent le plus
                                 de mots de `query` d'abord, puis les plus
                                 récentes ; sans mot, toutes
  get(owner, id), delete(owner, id)

Les refus de create sont en anglais (ils vont au modèle), sauf la borne
par compte (413), que l'outil dit à sa façon.

Même base que l'historique (conversations.db, sauvegardée avec lui).
"""

import json
import time
import uuid

from ..core import config
from . import conversations, owned

MAX_PER_USER = config.integer("tools.solution.max_per_user", 500, 1)
# Caractères d'une solution, tous champs confondus.
MAX_CHARS = config.integer("tools.solution.max_chars", 20_000, 1)
MAX_TITLE = 200
# Caractères de l'énoncé dans un résumé.
EXCERPT = 200
MAX_STEPS = 60
# Les textes que le modèle écrit, avec `steps` : tout est obligatoire.
TEXTS = ("title", "problem", "result")
# La nature d'une étape : une piste, une vérification, ce qu'elle montre,
# une piste écartée, la cause trouvée, ce qui a été fait.
KINDS = ("hypothesis", "check", "finding", "dead_end", "cause", "action")

_COLS = "id, title, problem, steps, result, model, created"

SolutionError = owned.OwnedError


def _tables(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS solutions (
        owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
        problem TEXT NOT NULL, steps TEXT NOT NULL, result TEXT NOT NULL,
        model TEXT NOT NULL, created REAL NOT NULL,
        PRIMARY KEY (owner, id))""")


_run = owned.runner(_tables)


def _meta(row) -> dict:
    s = dict(zip(_COLS.split(", "), row))
    return {**s, "steps": json.loads(s["steps"])}


def public(s: dict) -> dict:
    """Pour la page : la date en secondes (owned.seconds)."""
    return {**s, "created": owned.seconds(s["created"])}


def _check_id(sid) -> str:
    return owned.check_id(sid, "solution")


def _text(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SolutionError(f"`{name}` is required")
    return value.strip()


def _steps(value) -> list[dict]:
    """Les étapes vérifiées, `after` toujours rempli : sans lui, une étape
    découle de la précédente, la première du problème."""
    if not isinstance(value, list) or not value:
        raise SolutionError("`steps` must be a non-empty list of steps")
    if len(value) > MAX_STEPS:
        raise SolutionError(f"a solution holds at most {MAX_STEPS} steps (got {len(value)})")
    out = []
    for n, step in enumerate(value, 1):
        where = f"steps[{n}]"
        if not isinstance(step, dict):
            raise SolutionError(f"{where} must be an object")
        text = _text(step.get("text"), f"{where}.text")
        if step.get("kind") not in KINDS:
            raise SolutionError(f"`{where}.kind` must be one of {', '.join(KINDS)}")
        after = step.get("after")
        if after is None:
            after = [n - 1]
        if not isinstance(after, list) or not all(type(a) is int and 0 <= a < n for a in after):
            raise SolutionError(f"`{where}.after` must list numbers of earlier steps "
                                f"(0 = the problem, at most {n - 1} here)")
        out.append({"kind": step["kind"], "text": text, "after": sorted(set(after)) or [0]})
    return out


def create(owner: str, fields: dict) -> dict:
    texts = {name: _text(fields.get(name), name) for name in TEXTS}
    steps = _steps(fields.get("steps"))
    texts["title"] = " ".join(texts["title"].split())
    if len(texts["title"]) > MAX_TITLE:
        raise SolutionError(f"`title` holds at most {MAX_TITLE} characters")
    size = sum(map(len, texts.values())) + sum(len(s["text"]) for s in steps)
    if size > MAX_CHARS:
        raise SolutionError(f"a solution holds at most {MAX_CHARS} characters in all "
                            f"(got {size})")
    s = {"id": uuid.uuid4().hex[:16], **texts, "steps": steps,
         "model": str(fields.get("model") or ""), "created": time.time()}
    row = {**s, "steps": json.dumps(steps, ensure_ascii=False)}

    def q(c):
        owned.room(c, "solutions", owner, MAX_PER_USER, "solutions")
        c.execute(f"INSERT INTO solutions (owner, {_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (owner, *(row[k] for k in _COLS.split(", "))))
    _run(q)
    return s


def _summary(s: dict) -> dict:
    """Une solution dans une liste : l'énoncé en une ligne, coupé."""
    problem = " ".join(s["problem"].split())
    return {"id": s["id"], "title": s["title"], "model": s["model"], "created": s["created"],
            "problem": problem if len(problem) <= EXCERPT else problem[:EXCERPT] + "…"}


def search(owner: str, query: str, limit: int | None = None) -> tuple[list[dict], int]:
    words = set(conversations.fold(query).split())
    rows = _run(lambda c: c.execute(
        f"SELECT {_COLS} FROM solutions WHERE owner = ? ORDER BY created DESC, rowid DESC",
        (owner,)).fetchall())
    found = [_meta(r) for r in rows]
    if words:
        scored = []
        for s in found:
            text = conversations.fold("\n".join(
                [*(s[k] for k in TEXTS), *(step["text"] for step in s["steps"])]))
            if score := sum(w in text for w in words):
                scored.append((score, s))
        # Le tri est stable : à égalité, la plus récente reste devant.
        found = [s for _, s in sorted(scored, key=lambda x: -x[0])]
    return [_summary(s) for s in found[:limit]], len(found)


def get(owner: str, sid) -> dict | None:
    sid = _check_id(sid)
    row = _run(lambda c: c.execute(
        f"SELECT {_COLS} FROM solutions WHERE owner = ? AND id = ?", (owner, sid)).fetchone())
    return _meta(row) if row else None


def delete(owner: str, sid) -> bool:
    sid = _check_id(sid)
    return _run(lambda c: c.execute("DELETE FROM solutions WHERE owner = ? AND id = ?",
                                    (owner, sid)).rowcount > 0)
