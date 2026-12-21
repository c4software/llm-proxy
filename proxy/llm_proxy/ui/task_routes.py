"""
Les TÂCHES LONGUES du compte connecté (storage/tasks.py, ui/task_turn.py),
pour la page — jamais celles d'un autre. Actives avec [tasks].enabled ET
[ui].chat ; refusées sur un proxy ouvert (elles sont menées au nom d'un
compte ou d'une clé) et en incognito (elles écrivent dans la conversation).

  GET  /ui/tasks                {tasks, max_minutes, max_running, workspaces:
                                {conversation: {size, created}}}
  POST /ui/tasks                {conversation, prompt, minutes, model?} →
                                201 la tâche, lancée ; 404 conversation
                                inconnue, 409 une tâche y court déjà, 429
                                trop de tâches en cours pour le compte
  GET  /ui/tasks/{id}
  POST /ui/tasks/{id}/stop      → la tâche ; 409 si elle ne courait plus
  GET  /ui/conversations/{id}/workspace
                                l'archive du dossier de travail de la
                                dernière tâche de la conversation (tar.gz,
                                téléchargée) ; 404 sans archive

Pendant une tâche, la page n'écrit pas dans sa conversation : PUT
/ui/conversations/{id} et /ui/chat/completions y répondent 409
(`task_running`, conversation_routes.busy).
"""

import asyncio

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from ..access import accounts, fairshare
from ..access.auth import auth_required, ui_client
from ..core.httputil import error_response, json_only, parse_json
from ..core.settings import INCOGNITO
from ..storage import conversations, files, stats, tasks
from ..surfaces import chat_api
from . import dashboard, task_turn
from .conversation_routes import run

router = APIRouter()


def _closed():
    if not (tasks.ENABLED and dashboard.UI_CHAT and chat_api.ENABLED):
        return error_response("openai", 404, "unknown_route",
                              "tâches longues inactives ([tasks].enabled, [ui].chat, "
                              "[chat].hosted_tools)")
    if not auth_required():
        return error_response("openai", 403, "forbidden",
                              "proxy ouvert : les tâches longues exigent des comptes ou des clés")
    return None


@router.get("/ui/tasks")
async def ui_tasks(request: Request):
    if (bad := _closed()) is not None:
        return bad
    found, bad = await run(tasks.list_for, ui_client(request))
    if bad is not None:
        return bad
    kept, bad = await run(tasks.workspaces, ui_client(request))
    if bad is not None:
        return bad
    return {"tasks": [tasks.public(t) for t in found], "max_minutes": tasks.MAX_MINUTES,
            "max_running": tasks.MAX_RUNNING, "workspaces": kept}


@router.post("/ui/tasks")
async def ui_task_start(request: Request):
    if (bad := _closed() or json_only(request)) is not None:
        return bad
    if request.headers.get("x-incognito") == "1" or INCOGNITO.get():
        return error_response("openai", 400, "invalid_request_error",
                              "pas de tâche longue en incognito")
    body = parse_json(await request.body())
    if not isinstance(body, dict):
        return error_response("openai", 400, "invalid_request_error", "corps JSON attendu")
    owner = ui_client(request)
    cid = body.get("conversation")
    if not conversations.valid_id(cid if isinstance(cid, str) else ""):
        return error_response("openai", 400, "invalid_request_error",
                              "`conversation` : un identifiant de conversation")
    doc, bad = await run(conversations.get, owner, cid)
    if bad is not None:
        return bad
    if doc is None:               # une conversation incognito n'est jamais gardée
        return error_response("openai", 404, "not_found", "conversation inconnue")
    rights = accounts.GRANTED.get()
    t, bad = await run(tasks.create, owner, {
        "conversation": cid, "prompt": body.get("prompt"), "minutes": body.get("minutes"),
        "model": body.get("model") or doc.get("model"), "tools": doc.get("tools") or [],
        "rights": None if rights is None else sorted(rights),
        "account": fairshare.ACCOUNT.get(), "api_key_id": stats.CLIENT.get() or owner})
    if bad is not None:
        return bad
    task_turn.start(t)
    return JSONResponse(tasks.public(t), status_code=201)


@router.get("/ui/tasks/{tid}")
async def ui_task(request: Request, tid: str):
    if (bad := _closed()) is not None:
        return bad
    t, bad = await run(tasks.get, ui_client(request), tid)
    if bad is not None:
        return bad
    if t is None:
        return error_response("openai", 404, "not_found", "tâche inconnue")
    return tasks.public(t)


@router.post("/ui/tasks/{tid}/stop")
async def ui_task_stop(request: Request, tid: str):
    if (bad := _closed() or json_only(request)) is not None:
        return bad
    owner = ui_client(request)
    t, bad = await run(tasks.get, owner, tid)
    if bad is not None:
        return bad
    if t is None:
        return error_response("openai", 404, "not_found", "tâche inconnue")
    if not await task_turn.stop(owner, t["id"], "stopped", "arrêtée par l'utilisateur"):
        return error_response("openai", 409, "conflict", "la tâche ne courait plus")
    # Relue pour son issue ; purgée entre-temps (KEEP), telle qu'arrêtée.
    got = await asyncio.to_thread(tasks.get, owner, t["id"])
    return tasks.public(got or {**t, "status": "stopped", "error": "arrêtée par l'utilisateur"})


@router.get("/ui/conversations/{cid}/workspace")
async def ui_task_workspace(request: Request, cid: str):
    if (bad := _closed()) is not None:
        return bad
    if not conversations.valid_id(cid):
        return error_response("openai", 400, "invalid_request_error",
                              "identifiant de conversation invalide")
    data, bad = await run(tasks.workspace, ui_client(request), cid)
    if bad is not None:
        return bad
    if data is None:
        return error_response("openai", 404, "not_found", "aucun dossier de travail gardé")
    return Response(data, headers=files.served_headers(f"workspace-{cid}.tar.gz",
                                                       "application/gzip", False))
