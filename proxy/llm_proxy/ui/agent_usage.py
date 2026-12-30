"""
L'USAGE D'UN COMPTE au format des enregistrements du panneau d'agents
d'Omarchy (schemaVersion 1) : GET /v1/usage/agent avec une clé du proxy,
déposé tel quel dans ~/.local/state/omarchy/agents/usage/ (le service que
propose Configuration → Clients) ; sous /ui, les limites de l'onglet En
direct.

Ce que voit le client de la requête : son compte (toutes ses clés et sa
page), sa clé seule pour une clé du TOML non rattachée, tout pour un
proxy ouvert.

  limits  la part équitable du compte (une heure glissante), le forfait
          mensuel des backends à quotas qui sont les siens (ceux du TOML
          aussi pour un admin), et leurs buckets aux plafonds connus
          (compte, règle, famille, en-têtes ; pas le générique par
          défaut) servis depuis moins de activity.WINDOW s, la fenêtre la
          plus remplie ; sous /ui, le forfait aussi n'y est que si son
          backend a été demandé depuis ;
  stats   ses tokens par jour et par modèle, tout ce que la base garde
          ([stats].retention_days) : une requête vaut un « prompt », sans
          notion de session.
"""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..access import accounts, fairshare
from ..access.auth import client_keys
from ..storage import stats
from ..upstream import activity, backends, relaying

router = APIRouter()

RECORD_ID = "llm-proxy"
RECORD_NAME = "LLM proxy"
# Les noms de forfait (mistral.KINDS) tels que la page Quotas les montre.
BUDGET_LABELS = {"api": "API", "vibe": "Vibe"}


async def _admin() -> bool:
    """Le client voit-il les backends du TOML ? Un admin, ou tout client
    sans comptes (une clé du TOML seule, un proxy ouvert)."""
    uid = fairshare.ACCOUNT.get()
    if uid is None:
        return True
    user = await asyncio.to_thread(accounts.user, uid)
    return bool(user) and user["role"] == "admin"


async def _limits(live: bool) -> list[dict]:
    out = []
    client = fairshare.CLIENT.get()
    share = await relaying.share_of() if client is not None else None
    if share:
        out.append({"label": "Part équitable", "title": "Session",
                    "percent": min(fairshare.used(client) / share, 1.0), "resetsAt": ""})
    me, admin = fairshare.CLIENT.get() or "", await _admin()
    mine = [b for b in backends.quota_backends()
            if b.owner == me or (b.owner is None and admin)]
    if live:
        mine = [b for b in mine if b.quota_state.asked_within(activity.WINDOW)]
    await asyncio.gather(*(backends.read_for_page(b) for b in mine))
    for b in mine:
        for f in b.quota_state.budget or []:
            out.append({"label": f"{b.name} {BUDGET_LABELS.get(f['kind'], f['kind'])}",
                        "title": "Monthly", "percent": f["used_percent"] / 100,
                        "resetsAt": f["reset_at"] or ""})
        for q in backends.quota_view(b)["buckets"]:
            ago = q.get("used_ago")
            if q.get("source") == "générique" or ago is None or ago >= activity.WINDOW:
                continue
            windows = [(title, _filled(q[k])) for title, k in (("Minute", "minute"),
                                                               ("Daily", "day"))]
            windows = [w for w in windows if w[1] is not None]
            if windows:
                title, percent = max(windows, key=lambda w: w[1])
                out.append({"label": f"{b.name} {q['name']}", "title": title,
                            "percent": percent, "resetsAt": ""})
    return out


def _filled(window: dict) -> float | None:
    """La part prise d'une fenêtre du limiteur, requêtes ou tokens (la plus
    haute) ; None sans plafond."""
    parts = [used / cap for used, cap in ((window["requests"], window["max_requests"]),
                                          (window["tokens"], window["max_tokens"])) if cap]
    return min(max(parts), 1.0) if parts else None


def _stats(rows, tz) -> dict:
    """Le bloc de statistiques d'Omarchy (empty_stats/Stats.snapshot) :
    les jours sont ceux du fuseau `tz` (None : l'heure locale du proxy)."""
    now = datetime.now(tz) if tz else datetime.now()
    today = now.strftime("%Y-%m-%d")
    recent = {(now - timedelta(days=d)).strftime("%Y-%m-%d"): 0 for d in range(6, -1, -1)}
    out = {"todayPrompts": 0, "todaySessions": 0, "todayTotalTokens": 0,
           "todayTokensByModel": {}, "totalPrompts": 0, "totalSessions": 0,
           "modelUsage": {}}
    dates = set()
    for start, model, prompt, completion, cached, count in rows:
        # tz None : l'heure locale de la tranche, heure d'été comprise.
        day = datetime.fromtimestamp(start, tz).strftime("%Y-%m-%d")
        cached = min(cached or 0, prompt or 0)
        total = (prompt or 0) + (completion or 0)
        out["totalPrompts"] += count
        dates.add(day)
        if total > 0:
            bucket = out["modelUsage"].setdefault(model, {
                "inputTokens": 0, "outputTokens": 0,
                "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0})
            bucket["inputTokens"] += (prompt or 0) - cached
            bucket["outputTokens"] += completion or 0
            bucket["cacheReadInputTokens"] += cached
        if day in recent:
            recent[day] += total
        if day == today:
            out["todayPrompts"] += count
            out["todayTotalTokens"] += total
            if total > 0:
                by = out["todayTokensByModel"]
                by[model] = by.get(model, 0) + total
    out["recentDays"] = [{"date": d, "messageCount": n} for d, n in recent.items()]
    out["activeDays"] = len(dates)
    out["activeDates"] = sorted(dates)
    return out


async def record(request: Request, live: bool = False):
    """L'enregistrement du client de la requête ; `?tz=Europe/Paris` date
    les jours dans ce fuseau (défaut : celui du proxy). `live` : sans les
    limites des backends au repos."""
    name = request.query_params.get("tz")
    try:
        tz = ZoneInfo(name) if name else None
    except (ValueError, KeyError, OSError):
        return JSONResponse({"error": {"message": f"fuseau inconnu : {name}",
                                       "type": "invalid_request_error", "param": "tz"}},
                            status_code=400)
    rows = await run_in_threadpool(stats.slots, await client_keys())
    limits = await _limits(live)
    block = _stats(rows, tz)
    return {
        "schemaVersion": 1, "id": RECORD_ID, "name": RECORD_NAME,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "ready": bool(limits or block["totalPrompts"]),
        "hasLocalStats": False, "hasPromptStats": False, "scope": "account",
        "tierLabel": "", "usageStatusText": "", "authHelpText": "",
        "limits": limits, "limitsStale": False,
        "limitsFetchedAt": int(time.time() * 1000) if limits else 0,
        "retryAdvised": False,
        **block,
    }


@router.get("/v1/usage/agent")
async def agent_usage(request: Request):
    return await record(request)


@router.get("/ui/usage/agent")
async def ui_agent_usage(request: Request):
    """Pour l'onglet En direct, au cookie de la page."""
    return await record(request, live=True)
