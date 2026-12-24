"""
Les routes des PROFILS du chat de la page (storage/profiles.py), sous /ui
pour la session : toujours ceux du compte connecté. Les écritures exigent
un corps JSON (json_only) : une page tierce ne peut pas les déclencher.

  GET    /ui/profiles        les profils du compte, par nom
  PUT    /ui/profiles/{id}   crée ou remplace : {name, model, system,
                             reasoning, temperature, tools, device}
  DELETE /ui/profiles/{id}   supprime
"""

import asyncio

from fastapi import APIRouter, Request

from ..access.auth import ui_client
from ..core.httputil import json_only, parse_json
from ..storage import profiles
from .conversation_routes import closed, run

router = APIRouter()


@router.get("/ui/profiles")
async def ui_profiles(request: Request):
    if (off := closed()) is not None:
        return off
    return {"object": "list", "data": await asyncio.to_thread(profiles.list_all, ui_client(request))}


@router.put("/ui/profiles/{pid}")
async def ui_profile_save(request: Request, pid: str):
    if (off := closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    got, bad = await run(profiles.save, ui_client(request), pid, parse_json(await request.body()))
    return bad if bad is not None else got


@router.delete("/ui/profiles/{pid}")
async def ui_profile_delete(request: Request, pid: str):
    if (off := closed()) is not None:
        return off
    n, bad = await run(profiles.delete, ui_client(request), pid)
    return bad if bad is not None else {"id": pid, "deleted": bool(n)}
