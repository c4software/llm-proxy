"""
Les routes de l'HISTORIQUE du chat de la page (conversations.py), sous
/ui pour la session : toujours celles du compte connecté, jamais d'un
autre. Les écritures exigent un corps JSON (json_only) : une page tierce
ne peut pas les déclencher.

  GET    /ui/conversations          les conversations du compte ;
                                    ?summary=1 : leurs résumés (sans les
                                    messages), par pages : limit, offset ;
                                    ?q=… : les résumés de celles qui
                                    contiennent chaque mot
  GET    /ui/conversations/{id}     une conversation (le document entier)
  PUT    /ui/conversations/{id}     crée ou remplace (le document entier) →
                                    {id, saved, rev} ; If-Match: <rev> : 409
                                    si elle a changé depuis (autre onglet)
  PATCH  /ui/conversations/{id}     {title} : le titre seul, ou {pinned} :
                                    épinglée ou non → {id, rev} ; permis
                                    pendant une tâche longue
  POST   /ui/conversations/{id}/copy
                                    {until} : une nouvelle conversation, copie
                                    jusqu'à ce message compris, images et
                                    fichiers copiés → son résumé
  DELETE /ui/conversations/{id}     supprime, images et courses rangées
                                    comprises
  POST   /ui/assets                 garde une image ou un audio : {conversation, name,
                                    data (data URL)} → {id, url, type, size} ;
                                    `produced: true` : un fichier produit par
                                    un outil de la page, ou joint, de tout type
  GET    /ui/assets/{id}            le rend : en ligne une image ou un audio,
                                    en téléchargement le reste
"""

import asyncio

from fastapi import APIRouter, Request, Response

from ..access.auth import ui_client
from ..core.httputil import error_response, json_only, parse_json
from ..storage import conversations, files, runs, tasks
from . import dashboard, dataurl

router = APIRouter()



def closed() -> Response | None:
    if not dashboard.UI_CHAT:
        return error_response("openai", 404, "unknown_route",
                              "chat de la page désactivé ([ui].chat)")
    return None


BUSY = "task_running"


async def busy(owner: str, cid: str) -> Response | None:
    """409 si une tâche longue court dans la conversation `cid` du compte
    (ui/task_turn.py) : la page n'y écrit pas ; sinon None."""
    if not (tasks.ENABLED and cid) \
            or await asyncio.to_thread(tasks.running_in, owner, cid) is None:
        return None
    return error_response("openai", 409, BUSY,
                          "une tâche longue est en cours dans cette conversation : "
                          "l'arrêter pour y écrire")


def revision(request: Request) -> tuple[int | None, Response | None]:
    """La révision d'If-Match, None sans cet en-tête ; ou la réponse 400."""
    base = request.headers.get("if-match")
    try:
        return None if base is None else int(base.strip().strip('"')), None
    except ValueError:
        return None, error_response("openai", 400, "invalid_request_error",
                                    "If-Match : une révision (entier) attendue")


async def run(fn, *args):
    """Une opération du magasin → (résultat, None) ou (None, réponse)."""
    try:
        return await asyncio.to_thread(fn, *args), None
    except conversations.HistoryError as exc:
        return None, error_response("openai", exc.status, "invalid_request_error", str(exc))
    except conversations.Conflict as exc:
        return None, error_response("openai", 409, "conflict", str(exc),
                                    headers={"etag": f'"{exc.rev}"'})


MAX_PAGE = 200


def _int(value, default: int, top: int) -> int:
    try:
        return max(0, min(int(value), top))
    except (TypeError, ValueError):
        return default


@router.get("/ui/conversations")
async def ui_conversations(request: Request):
    if (off := closed()) is not None:
        return off
    owner = ui_client(request)
    params = request.query_params
    limit = _int(params.get("limit"), 50, MAX_PAGE)
    if params.get("q") is not None:
        data = await asyncio.to_thread(conversations.search, owner, params["q"], limit)
        return {"object": "list", "data": data}
    if params.get("summary") in ("1", "true"):
        offset = _int(params.get("offset"), 0, 10**9)
        data = await asyncio.to_thread(conversations.summaries, owner, limit + 1, offset)
        more = len(data) > limit
        return {"object": "list", "data": data[:limit],
                "next": offset + limit if more else None,
                "usage": await asyncio.to_thread(conversations.usage, owner)}
    data = await asyncio.to_thread(conversations.list_all, owner)
    return {"object": "list", "data": data,
            "usage": await asyncio.to_thread(conversations.usage, owner)}


@router.get("/ui/conversations/{cid}")
async def ui_conversation(request: Request, cid: str):
    if (off := closed()) is not None:
        return off
    doc, bad = await run(conversations.get, ui_client(request), cid)
    if bad is not None:
        return bad
    if doc is None:
        return error_response("openai", 404, "not_found", "conversation inconnue")
    return doc


@router.put("/ui/conversations/{cid}")
async def ui_conversation_save(request: Request, cid: str):
    if (off := closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    base, bad = revision(request)
    if bad is not None:
        return bad
    if (bad := await busy(ui_client(request), cid)) is not None:
        return bad
    rev, bad = await run(conversations.save, ui_client(request), cid,
                         parse_json(await request.body()), base)
    return bad if bad is not None else {"id": cid, "saved": True, "rev": rev}


@router.patch("/ui/conversations/{cid}")
async def ui_conversation_change(request: Request, cid: str):
    """{"title"} ou {"pinned"} : l'un seul, permis pendant une tâche longue."""
    if (off := closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    body = parse_json(await request.body())
    match body if isinstance(body, dict) and len(body) == 1 else None:
        case {"title": str(title)}:
            change = conversations.retitle, ui_client(request), cid, title
        case {"pinned": bool(pinned)}:
            change = conversations.pin, ui_client(request), cid, pinned
        case _:
            return error_response("openai", 400, "invalid_request_error",
                                  "`title` (texte) ou `pinned` (booléen) attendu")
    rev, bad = await run(*change)
    if bad is not None:
        return bad
    if rev is None:
        return error_response("openai", 404, "not_found", "conversation inconnue")
    return {"id": cid, "rev": rev}


@router.post("/ui/conversations/{cid}/copy")
async def ui_conversation_copy(request: Request, cid: str):
    if (off := closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    body = parse_json(await request.body())
    until = body.get("until") if isinstance(body, dict) else None
    if not isinstance(until, str):
        return error_response("openai", 400, "invalid_request_error", "`until` (un message) attendu")
    made, bad = await run(conversations.copy, ui_client(request), cid, until)
    if bad is None and made is None:
        bad = error_response("openai", 404, "not_found", "conversation inconnue")
    return bad if bad is not None else made


@router.delete("/ui/conversations/{cid}")
async def ui_conversation_delete(request: Request, cid: str):
    if (off := closed()) is not None:
        return off
    if conversations.valid_id(cid):
        # Ici : task_turn passe par webhook_turn, qui importe le tableau de bord.
        from . import task_turn
        await task_turn.forget(ui_client(request), cid)
    n, bad = await run(conversations.delete, ui_client(request), cid)
    if bad is not None:
        return bad
    if n:
        await asyncio.to_thread(runs.forget, ui_client(request), cid)
    return {"id": cid, "deleted": bool(n)}


@router.post("/ui/assets")
async def ui_asset_add(request: Request):
    if (off := closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    body = parse_json(await request.body())
    data = dataurl.decode(body.get("data")) if isinstance(body, dict) else None
    if data is None:
        return error_response("openai", 400, "invalid_request_error",
                              "corps JSON attendu : {conversation, name, data (data URL "
                              "en base64)}")
    got, bad = await run(conversations.add_asset, ui_client(request),
                         body.get("conversation"), str(body.get("name") or ""), data,
                         body.get("produced") is True)
    return bad if bad is not None else got


@router.get("/ui/assets/{aid}")
async def ui_asset(request: Request, aid: str):
    if (off := closed()) is not None:
        return off
    row = await asyncio.to_thread(conversations.asset, ui_client(request), aid)
    if row is None:
        return error_response("openai", 404, "not_found", "fichier inconnu")
    kind, name, data = row
    # Un fichier ne change jamais sous son identifiant ; privé : lié à la
    # session.
    headers = files.served_headers(name, kind, kind != conversations.DOWNLOAD)
    headers["cache-control"] = "private, max-age=31536000, immutable"
    return Response(data, headers=headers)
