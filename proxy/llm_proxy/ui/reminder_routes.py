"""
Les RAPPELS du compte connecté (storage/reminders.py), pour la page
(Configuration → Rappels) — jamais ceux d'un autre. Actifs avec
[tools.reminder].enabled ET [ui].chat. Le modèle les crée (l'outil
`reminder`) ; la page les montre, les suspend et les supprime.

  GET    /ui/reminders          {reminders, max (par compte), max_per_day}
  PUT    /ui/reminders/{id}     {paused} : un rappel récurrent suspendu ou
                                repris (409 : ponctuel, ou expiré)
  DELETE /ui/reminders/{id}
"""

from fastapi import APIRouter, Request

from ..access.auth import ui_client
from ..core.httputil import error_response, json_only, parse_json
from ..storage import reminders
from ..tools import reminder as tool
from . import reminder_turn
from .conversation_routes import run

router = APIRouter()


def _closed():
    if not tool.TOOL.enabled:
        return error_response("openai", 404, "unknown_route",
                              "rappels inactifs ([tools.reminder].enabled, [ui].chat)")
    return None


@router.get("/ui/reminders")
async def ui_reminders(request: Request):
    if (bad := _closed()) is not None:
        return bad
    found, bad = await run(reminders.list_for, ui_client(request))
    if bad is not None:
        return bad
    return {"reminders": [reminders.public(r) for r in found],
            "max": reminders.MAX_PER_USER, "max_per_day": reminder_turn.MAX_PER_DAY}


@router.put("/ui/reminders/{rid}")
async def ui_reminder_update(request: Request, rid: str):
    if (bad := _closed() or json_only(request)) is not None:
        return bad
    body = parse_json(await request.body())
    if not isinstance(body, dict) or not isinstance(body.get("paused"), bool):
        return error_response("openai", 400, "invalid_request_error", "`paused` (booléen) attendu")
    r, bad = await run(reminders.pause, ui_client(request), rid, body["paused"])
    if bad is not None:
        return bad
    if r is None:
        return error_response("openai", 404, "not_found", "rappel inconnu")
    return {"reminder": reminders.public(r)}


@router.delete("/ui/reminders/{rid}")
async def ui_reminder_delete(request: Request, rid: str):
    if (bad := _closed()) is not None:
        return bad
    n, bad = await run(reminders.delete, ui_client(request), rid)
    return bad if bad is not None else {"id": rid, "deleted": bool(n)}
