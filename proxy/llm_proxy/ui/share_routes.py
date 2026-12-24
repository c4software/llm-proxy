"""
Le PARTAGE d'une conversation par un lien (storage/shares.py), actif avec
[ui].share.

Pour la session de la page, ses conversations seulement :

  GET    /ui/shares                     {shares} : les partages du compte
  POST   /ui/conversations/{id}/share   {days, details} : le fait, ou le
                                        refait au même lien → {share} ;
                                        If-Match: <rev> : 409 si la
                                        conversation a changé depuis
  DELETE /ui/conversations/{id}/share   le lien cesse de répondre

Pour qui a le lien, SANS clé ni session (auth.require_proxy_key) — le
jeton vaut droit d'accès. Tout est sous /share/, pour qu'un reverse proxy
puisse n'ouvrir que ce préfixe :

  GET /share/{jeton}                    la page (web/static/share.html)
  GET /share/static/…                   ses scripts, ses styles, son icône
  GET /share/{jeton}/data               la copie : {title, created, messages}
  GET /share/{jeton}/assets/{id}        une image ou un audio de la copie

Un lien inconnu, révoqué, échu, ou d'un compte qui n'est plus actif : 404,
sans dire lequel.
"""

import asyncio

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from ..access import auth
from ..access.auth import SHARE_PREFIX, ui_client
from ..core.httputil import error_response, json_only, parse_json
from ..storage import conversations, files, shares
from . import static_files
from .conversation_routes import busy, closed as chat_closed, revision, run

router = APIRouter()

# La politique de contenu et celle du référent sont dans share.html : un
# reverse proxy qui pose les siennes en en-tête ne les efface pas.
HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
}


def closed() -> Response | None:
    if (off := chat_closed()) is not None:
        return off
    if not shares.ENABLED:
        return error_response("openai", 404, "unknown_route",
                              "partage désactivé ([ui].share)")
    return None


def _shown(share: dict) -> dict:
    """Un partage pour la page : l'adresse du lien à la place du jeton,
    entière si le proxy connaît la sienne (shares.PUBLIC_URL)."""
    return {**{k: v for k, v in share.items() if k != "token"},
            "url": f"{shares.PUBLIC_URL}{SHARE_PREFIX}{share['token']}"}


@router.get("/ui/shares")
async def ui_shares(request: Request):
    if (off := closed()) is not None:
        return off
    got, bad = await run(shares.listing, ui_client(request))
    return bad if bad is not None else {"shares": [_shown(s) for s in got]}


@router.post("/ui/conversations/{cid}/share")
async def ui_share_create(request: Request, cid: str):
    if (off := closed()) is not None:
        return off
    if (bad := json_only(request)) is not None:
        return bad
    body = parse_json(await request.body())
    days = body.get("days") if isinstance(body, dict) else None
    if type(days) is not int:
        return error_response("openai", 400, "invalid_request_error",
                              "corps JSON attendu : {days, details}")
    base, bad = revision(request)
    if bad is None:
        bad = await busy(ui_client(request), cid)
    if bad is not None:
        return bad
    got, bad = await run(shares.create, ui_client(request), cid, days,
                         body.get("details") is True, base)
    return bad if bad is not None else {"share": _shown(got)}


@router.delete("/ui/conversations/{cid}/share")
async def ui_share_revoke(request: Request, cid: str):
    if (off := closed()) is not None:
        return off
    n, bad = await run(shares.revoke, ui_client(request), cid)
    return bad if bad is not None else {"id": cid, "deleted": bool(n)}


# ── par le lien ─────────────────────────────────────────────────────────

def _open(find, *args):
    """Ce que rend `find` (shares.read, shares.asset), si le partage est ouvert
    et son compte toujours actif. BLOQUANT."""
    if closed() is not None or (got := find(*args)) is None:
        return None
    owner, found = got
    return found if owner in auth.live_owners() else None


def _unknown() -> Response:
    return error_response("openai", 404, "not_found",
                          "ce lien n'existe pas, ou plus", headers=HEADERS)


@router.api_route(SHARE_PREFIX + "static/{path:path}", methods=["GET", "HEAD"])
async def share_static(path: str, request: Request):
    return await static_files.served(path, request, static_files.SHARE)


@router.api_route(SHARE_PREFIX + "{token}", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def share_page(token: str):
    html = static_files.page(static_files.SHARE + "share.html")
    if html is None:
        return _unknown()
    found = await asyncio.to_thread(_open, shares.read, token)
    return HTMLResponse(html, status_code=404 if found is None else 200, headers=HEADERS)


@router.api_route(SHARE_PREFIX + "{token}/data", methods=["GET", "HEAD"])
async def share_data(token: str):
    copy = await asyncio.to_thread(_open, shares.read, token)
    return _unknown() if copy is None else JSONResponse(copy, headers=HEADERS)


@router.api_route(SHARE_PREFIX + "{token}/assets/{aid}", methods=["GET", "HEAD"])
async def share_asset(token: str, aid: str):
    row = await asyncio.to_thread(_open, shares.asset, token, aid)
    if row is None:
        return _unknown()
    kind, name, data = row
    return Response(data, headers={
        **files.served_headers(name, kind, kind != conversations.DOWNLOAD), **HEADERS})
