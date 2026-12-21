"""
`finish_task` : le modèle dit qu'une TÂCHE LONGUE (storage/tasks.py,
ui/task_turn.py) est finie — `done` — ou qu'il ne peut pas la finir —
`blocked` —, avec un résumé pour l'utilisateur. N'existe que dans un tour
de tâche (CURRENT posé par la boucle) : ailleurs, l'outil est inactif, ni
présenté ni listé. Le proxy décide ensuite : une relance de vérification,
ou la fin de la tâche.

`clock` lit aussi CURRENT : l'échéance et le temps restant.
"""

import math
from contextvars import ContextVar
from dataclasses import dataclass

from .. import prompts
from ..storage import tasks
from .contract import Call, Offer, Result, Tool, ToolError, ToolName

NAME = ToolName.FINISH_TASK
OUTCOMES = ("done", "blocked")
MAX_SUMMARY = 4000


@dataclass
class Current:
    """La tâche du tour : son échéance (s, epoch), le bac de sa
    conversation (tools.Call.session, code_execution.session_of), et
    l'issue que le modèle a donnée pendant le tour (None : pas encore)."""
    deadline: float
    session: str = ""
    outcome: str | None = None
    summary: str = ""


CURRENT: ContextVar[Current | None] = ContextVar("task", default=None)


def left(seconds: float) -> str:
    """Le temps restant avant l'échéance, écrit comme la page
    (lib/format.js, timeLeft) : « 45 min », « 3 h 12 », arrondi
    à la minute supérieure des secondes entières restantes (« 0 min »
    seulement à l'échéance)."""
    minutes = max(0, math.ceil(math.floor(seconds) / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d}"


class FinishTask(Tool):
    name = NAME
    offered = frozenset({Offer.WEB})
    max_calls = 1

    @property
    def enabled(self) -> bool:
        return tasks.ENABLED and CURRENT.get() is not None

    def prompt(self, present) -> str:
        return prompts.text("finish_task.description")

    def parameters(self, present) -> dict:
        return prompts.resolve({
            "type": "object",
            "properties": {
                "outcome": {"type": "string", "enum": list(OUTCOMES),
                            "description": prompts.ref("finish_task.param.outcome")},
                "summary": {"type": "string",
                            "description": prompts.ref("finish_task.param.summary")},
            },
            "required": ["outcome", "summary"],
        })

    def summary(self, args: dict, result: Result | None = None) -> dict:
        return {"type": NAME, "outcome": str(args.get("outcome") or "")}

    async def run(self, args: dict, call: Call) -> Result:
        current = CURRENT.get()
        if current is None:
            raise ToolError("unavailable", "there is no long task running here.")
        outcome, summary = args.get("outcome"), args.get("summary")
        if outcome not in OUTCOMES:
            raise ToolError("invalid_input", "`outcome` must be \"done\" or \"blocked\".")
        if not isinstance(summary, str) or not summary.strip():
            raise ToolError("invalid_input", "`summary` must be a non-empty string.")
        current.outcome, current.summary = outcome, summary.strip()[:MAX_SUMMARY]
        return Result(prompts.text("finish_task.recorded"))


TOOL = FinishTask()
