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

Une solution ne se MODIFIE pas : ce module n'a pas d'opération qui en
change le texte. Une correction est une nouvelle solution, qui désigne celle
qu'elle remplace (`replaces`) ; seule la page supprime. Les corrections
successives forment une chaîne, sans branche : corriger une solution déjà
remplacée, c'est corriger la dernière de sa chaîne.

  create(owner, fields)          → la solution ; OwnedError si refusée
  search(owner, query, limit, current)
                                 (résumés, `limit` au plus ; nombre
                                 trouvé) : celles qui contiennent le plus
                                 de mots de `query` d'abord, puis les plus
                                 récentes ; sans mot, toutes. `current` :
                                 à la place d'une solution remplacée, la
                                 dernière de sa chaîne
  get(owner, id)                 la solution ; `replaces` et `replaced_by`
                                 (la dernière de la chaîne) : {id, title}
  mark_read(owner, id)           compte une relecture par un modèle
  delete(owner, id)

Les refus de create sont en anglais (ils vont au modèle), sauf la borne
par compte (413), que l'outil dit à sa façon.

Même base que l'historique (conversations.db, sauvegardée avec lui).
"""

import json
import string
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

_COLS = "id, title, problem, steps, result, model, created, replaces"
# Son usage, à part de ce qui a été écrit : les relectures par un modèle.
_READ = f"{_COLS}, reads, last_read"

# Autour d'un mot cherché, sans compter dans la recherche.
_PUNCTUATION = string.punctuation + "«»“”‘’…"

SolutionError = owned.OwnedError


def _tables(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS solutions (
        owner TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
        problem TEXT NOT NULL, steps TEXT NOT NULL, result TEXT NOT NULL,
        model TEXT NOT NULL, created REAL NOT NULL,
        PRIMARY KEY (owner, id))""")
    owned.add_columns(c, "solutions", {"replaces": "TEXT NOT NULL DEFAULT ''",
                                       "reads": "INTEGER NOT NULL DEFAULT 0", "last_read": "REAL"})


_run = owned.runner(_tables)


def _meta(row) -> dict:
    s = dict(zip(_READ.split(", "), row))
    return {**s, "steps": json.loads(s["steps"])}


def _corrections(c, owner: str) -> dict[str, str]:
    """Solution remplacée → sa correction (la plus récente, s'il y en a deux)."""
    return dict(c.execute("SELECT replaces, id FROM solutions WHERE owner = ? AND replaces != '' "
                          "ORDER BY created, rowid", (owner,)))


def _last(newer: dict[str, str], sid: str) -> str:
    """La dernière de la chaîne de corrections de `sid` ; lui-même sinon.
    Une boucle (une base restaurée) s'arrête au premier retour."""
    seen = {sid}
    while (after := newer.get(sid)) and after not in seen:
        seen.add(sid := after)
    return sid


def _title(c, owner: str, sid: str) -> dict | None:
    row = c.execute("SELECT id, title FROM solutions WHERE owner = ? AND id = ?", (owner, sid)).fetchone()
    return {"id": row[0], "title": row[1]} if row else None


def public(s: dict) -> dict:
    """Pour la page : les dates en secondes (owned.seconds)."""
    return {**s, "created": owned.seconds(s["created"]), "last_read": owned.seconds(s["last_read"])}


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
    replaces = fields.get("replaces") or ""       # "" : le modèle l'a rempli à vide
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
         "model": str(fields.get("model") or ""), "created": time.time(), "replaces": ""}

    def q(c):
        owned.room(c, "solutions", owner, MAX_PER_USER, "solutions")
        if replaces:
            if not isinstance(replaces, str) or not _title(c, owner, replaces):
                raise SolutionError("`replaces` must be the id of a saved solution, given by search")
            s["replaces"] = _last(_corrections(c, owner), replaces)
        row = {**s, "steps": json.dumps(steps, ensure_ascii=False)}
        c.execute(f"INSERT INTO solutions (owner, {_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (owner, *(row[k] for k in _COLS.split(", "))))
    _run(q)
    return s


def _summary(s: dict) -> dict:
    """Une solution dans une liste : l'énoncé en une ligne, coupé."""
    problem = " ".join(s["problem"].split())
    return {**{k: s[k] for k in ("id", "title", "model", "created", "reads", "last_read", "replaced")},
            "problem": problem if len(problem) <= EXCERPT else problem[:EXCERPT] + "…"}


def search(owner: str, query: str, limit: int | None = None,
           current: bool = False) -> tuple[list[dict], int]:
    # Un message d'erreur collé : la ponctuation autour des mots ne compte pas.
    words = {w.strip(_PUNCTUATION) for w in conversations.fold(query).split()} - {""}
    rows, newer = _run(lambda c: (c.execute(
        f"SELECT {_READ} FROM solutions WHERE owner = ? ORDER BY created DESC, rowid DESC",
        (owner,)).fetchall(), _corrections(c, owner)))
    found = [{**_meta(r), "replaced": r[0] in newer} for r in rows]
    by_id = {s["id"]: s for s in found}
    if words:
        scored = []
        for s in found:
            text = conversations.fold("\n".join(
                [*(s[k] for k in TEXTS), *(step["text"] for step in s["steps"])]))
            if score := sum(w in text for w in words):
                scored.append((score, s))
        # Le tri est stable : à égalité, la plus récente reste devant.
        found = [s for _, s in sorted(scored, key=lambda x: -x[0])]
    if current:
        found = [by_id[sid] for sid in dict.fromkeys(_last(newer, s["id"]) for s in found)]
    return [_summary(s) for s in found[:limit]], len(found)


def graph_entries(owner: str) -> list[dict]:
    """Les métadonnées du graphe : id, titre et solution corrigée.

    La requête est bornée au propriétaire ; le texte des solutions n'en
    fait pas partie et n'est jamais copié dans le graphe des connaissances.
    """
    rows = _run(lambda c: c.execute(
        "SELECT id, title, replaces FROM solutions WHERE owner = ? "
        "ORDER BY id", (owner,)).fetchall())
    return [{"id": sid, "title": title, "replaces": replaces}
            for sid, title, replaces in rows]


def get(owner: str, sid) -> dict | None:
    sid = _check_id(sid)

    def q(c):
        row = c.execute(f"SELECT {_READ} FROM solutions WHERE owner = ? AND id = ?", (owner, sid)).fetchone()
        if not row:
            return None
        s, last = _meta(row), _last(_corrections(c, owner), sid)
        return {**s, "replaces": _title(c, owner, s["replaces"]),
                "replaced_by": _title(c, owner, last) if last != sid else None}
    return _run(q)


def mark_read(owner: str, sid: str) -> None:
    _run(lambda c: c.execute("UPDATE solutions SET reads = reads + 1, last_read = ? "
                             "WHERE owner = ? AND id = ?", (time.time(), owner, sid)))


def delete(owner: str, sid) -> bool:
    sid = _check_id(sid)

    def q(c):
        row = c.execute("SELECT replaces FROM solutions WHERE owner = ? AND id = ?", (owner, sid)).fetchone()
        if row:
            # Celle qui la remplaçait remplace celle d'avant : la chaîne tient.
            c.execute("UPDATE solutions SET replaces = CASE WHEN id = ?1 THEN '' ELSE ?1 END "
                      "WHERE owner = ?2 AND replaces = ?3", (row[0], owner, sid))
            c.execute("DELETE FROM solutions WHERE owner = ? AND id = ?", (owner, sid))
        return row is not None
    return _run(q)
