"""
Les PROFILS du chat de la page : des réglages de conversation nommés
(modèle, prompt système, réflexion, température, outils), liés au COMPTE
connecté (auth.ui_client) comme l'historique et rangés avec lui
(conversations.db ; règles communes : owned.py).

L'identifiant vient de la page. Un modèle ou un outil qui n'existe plus
reste dans le profil : la page l'écarte quand elle l'applique.
"""

import json
import time

from . import owned

MAX_PROFILES = 50
MAX_SYSTEM = 100_000                       # caractères du prompt système
MAX_TOOLS = 200
REASONING = ("auto", "none", "low", "medium", "high")

ProfileError = owned.OwnedError


def _table(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS profiles (
        owner TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL,
        settings TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY (owner, id))""")


_run = owned.runner(_table)


def _names(body: dict, field: str) -> list[str]:
    names = body.get(field)
    if not isinstance(names, list) or len(names) > MAX_TOOLS \
            or not all(isinstance(n, str) and 0 < len(n) <= 200 for n in names):
        raise ProfileError(f"`{field}` : une liste de noms ({MAX_TOOLS} au plus)")
    return names


def _settings(body: dict) -> dict:
    model, system = body.get("model"), body.get("system")
    if not isinstance(model, str) or len(model) > 300:
        raise ProfileError("`model` : un nom de modèle")
    if not isinstance(system, str) or len(system) > MAX_SYSTEM:
        raise ProfileError(f"`system` : un texte de {MAX_SYSTEM} caractères au plus")
    if body.get("reasoning") not in REASONING:
        raise ProfileError("`reasoning` : " + ", ".join(REASONING))
    temperature = body.get("temperature")
    if temperature is not None and (isinstance(temperature, bool)
                                    or not isinstance(temperature, int | float)
                                    or not 0 <= temperature <= 2):
        raise ProfileError("`temperature` : entre 0 et 2, ou null")
    return {"model": model, "system": system, "reasoning": body["reasoning"],
            "temperature": temperature, "tools": _names(body, "tools"),
            "device": _names(body, "device")}


def list_all(owner: str) -> list[dict]:
    """Les profils du compte, par nom."""
    rows = _run(lambda c: c.execute(
        "SELECT id, name, settings FROM profiles WHERE owner = ?", (owner,)).fetchall())
    return [{"id": pid, "name": name, **json.loads(settings)}
            for pid, name, settings in sorted(rows, key=lambda r: r[1].casefold())]


def save(owner: str, pid: str, body) -> dict:
    """Crée ou remplace le profil `pid`."""
    owned.check_id(pid, "profil")
    name, settings = owned.name(owned.body(body).get("name")), _settings(body)

    def q(c):
        if owned.taken(c, "profiles", owner, name, but=pid):
            raise ProfileError("un profil porte déjà ce nom")
        if not c.execute("SELECT 1 FROM profiles WHERE owner = ? AND id = ?", (owner, pid)).fetchone():
            owned.room(c, "profiles", owner, MAX_PROFILES, "profils")
        c.execute("INSERT INTO profiles (owner, id, name, settings, created) VALUES (?, ?, ?, ?, ?) "
                  "ON CONFLICT (owner, id) DO UPDATE SET name = excluded.name, "
                  "settings = excluded.settings",
                  (owner, pid, name, json.dumps(settings, ensure_ascii=False), time.time()))
    _run(q)
    return {"id": pid, "name": name, **settings}


def delete(owner: str, pid: str) -> int:
    owned.check_id(pid, "profil")
    return _run(lambda c: c.execute("DELETE FROM profiles WHERE owner = ? AND id = ?",
                                    (owner, pid)).rowcount)
