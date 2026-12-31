"""
Le GRAPHE des connaissances du compte connecté (tools/knowledge.py), pour
la page (Connaissances → Graphe) : les notes de l'outil `memory`, les
solutions de l'outil `solution` et leurs liens. Il existe dès que l'un des
deux est actif.

  GET /ui/knowledge/graph   les nœuds et les liens, sans contenu de fichier
"""

import asyncio

from fastapi import APIRouter, Request

from .. import tools
from ..access.auth import ui_client
from ..core.httputil import error_response
from ..tools import knowledge

router = APIRouter()


@router.get("/ui/knowledge/graph")
async def ui_knowledge_graph(request: Request):
    memory_on = tools.memory.ENABLED
    solutions_on = tools.solution.TOOL.enabled
    if not memory_on and not solutions_on:
        return error_response("openai", 404, "unknown_route",
                              "connaissances désactivées ([tools.memory] et [tools.solution])")
    return await asyncio.to_thread(knowledge.graph, ui_client(request),
                                   memory_on, solutions_on)
