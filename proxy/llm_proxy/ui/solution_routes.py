"""
Les SOLUTIONS du compte connecté (storage/solutions.py), pour la page
(Connaissances → Solutions) — jamais celles d'un autre. Actives avec
[tools.solution].enabled. Le modèle les écrit (l'outil `solution`) ; la
page les lit et les supprime, rien ne les modifie.

  GET    /ui/solutions          {solutions (résumés), max (par compte)} ;
                                `?q=` : celles qui contiennent ces mots
  GET    /ui/solutions/{id}     {solution}, entière
  DELETE /ui/solutions/{id}
"""

from fastapi import APIRouter, Request

from ..access.auth import ui_client
from ..core.httputil import error_response
from ..storage import solutions
from ..tools import solution as tool
from .conversation_routes import run

router = APIRouter()


def _closed():
    if not tool.TOOL.enabled:
        return error_response("openai", 404, "unknown_route",
                              "solutions inactives ([tools.solution].enabled)")
    return None


@router.get("/ui/solutions")
async def ui_solutions(request: Request, q: str = ""):
    if (bad := _closed()) is not None:
        return bad
    got, bad = await run(solutions.search, ui_client(request), q)
    if bad is not None:
        return bad
    return {"solutions": [solutions.public(s) for s in got[0]], "max": solutions.MAX_PER_USER}


@router.get("/ui/solutions/{sid}")
async def ui_solution(request: Request, sid: str):
    if (bad := _closed()) is not None:
        return bad
    s, bad = await run(solutions.get, ui_client(request), sid)
    if bad is not None:
        return bad
    if s is None:
        return error_response("openai", 404, "not_found", "solution inconnue")
    return {"solution": solutions.public(s)}


@router.delete("/ui/solutions/{sid}")
async def ui_solution_delete(request: Request, sid: str):
    if (bad := _closed()) is not None:
        return bad
    n, bad = await run(solutions.delete, ui_client(request), sid)
    return bad if bad is not None else {"id": sid, "deleted": bool(n)}
