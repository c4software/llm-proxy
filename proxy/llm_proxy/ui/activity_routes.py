"""
L'ACTIVITÉ EN DIRECT, pour l'onglet En direct de la page (Activité) :

  GET /ui/activity   ce qui tourne maintenant et ce qui a tourné depuis
                     activity.WINDOW secondes (upstream/activity.py), les
                     vitesses des modèles minute par minute, et les
                     tâches longues en cours

Ce que voit la page : tout, compte par compte, pour un admin (ou sans
comptes : un proxy ouvert) — comme les statistiques (usage_api.own_keys) ;
pour un autre compte, ses seules requêtes, et du proxy entier des nombres
sans nom (`totals`). Jamais de contenu : ni message, ni consigne.
"""

import asyncio
import time
from collections import defaultdict

from fastapi import APIRouter, Request

from ..access import accounts
from ..access.auth import ui_client
from ..storage import tasks
from ..upstream import activity
from .usage_api import own_keys

router = APIRouter()


def _labels(pairs: set) -> dict:
    """Le nom à montrer de chaque (client, compte) : le compte (nom, sinon
    e-mail), une clé seule par le début de son condensé. BLOQUANT."""
    out = {}
    for client, account in pairs:
        user = accounts.user(account) if account is not None else None
        out[client, account] = (user["name"] or user["email"]) if user \
            else ("proxy ouvert" if not client else f"clé {client[:8]}")
    return out


def _view(admin: bool, me: str, now: float) -> dict:
    """La réponse, pour un admin (tout, nommé) ou pour le client `me`.
    BLOQUANT (les noms des comptes, les tâches)."""
    running, recent = activity.running(), activity.recent(now)
    found = tasks.running(None if admin else me)
    # Un seul passage sur la fenêtre : les totaux du proxy, les groupes vus.
    active = {(e.client, e.account) for e in running}
    tokens = errors = 0
    groups: dict = defaultdict(lambda: {"requests": 0, "tokens": 0, "errors": 0})
    for d in recent:
        e = d.entry
        active.add((e.client, e.account))
        tokens += d.tokens
        errors += d.status >= 400
        if admin or e.client == me:
            g = groups[e.client, e.account, e.source, e.model, e.backend]
            g["requests"] += 1
            g["tokens"] += d.tokens
            g["errors"] += d.status >= 400
    totals = {"running": len(running), "requests": len(recent), "tokens": tokens,
              "errors": errors, "accounts": len(active)}
    if not admin:
        running = [e for e in running if e.client == me]
    names = _labels({(e.client, e.account) for e in running}
                    | {(c, a) for c, a, *_ in groups}
                    | {(t["owner"], t["account"]) for t in found}) if admin else {}

    def who(client, account) -> dict:
        return {"account": names[client, account]} if admin else {}
    return {
        "admin": admin,
        "window_seconds": activity.WINDOW,
        "totals": totals,
        "running": sorted(({**who(e.client, e.account), "source": e.source, "model": e.model,
                            "backend": e.backend, "seconds": round(max(now - e.started, 0.0), 1)}
                           for e in running), key=lambda r: -r["seconds"]),
        "recent": sorted(({**who(c, a), "source": s, "model": m, "backend": b, **g}
                          for (c, a, s, m, b), g in groups.items()),
                         key=lambda r: -r["requests"]),
        "speeds": [{"model": m, **kinds} for m, kinds in
                   sorted(activity.speeds(now, None if admin else me).items())],
        "tasks": [{**who(t["owner"], t["account"]), "model": t["model"],
                   "rounds": t["rounds"], "deadline": t["deadline"]} for t in found],
    }


@router.get("/ui/activity")
async def ui_activity(request: Request):
    admin = await own_keys(request) is None
    return await asyncio.to_thread(_view, admin, ui_client(request), time.monotonic())
