"""
`clock` : l'heure du proxy, pour un modèle qui n'a pas d'horloge. En UTC,
et dans le fuseau IANA demandé (`timezone`) ; dans une tâche longue
(finish_task.CURRENT), son échéance et le temps restant. Sans réseau.

Côté page, `device_context` (un outil du navigateur) donne en plus le fuseau
et la langue de l'appareil, que le proxy ne connaît pas ; `clock` sert
surtout là où il n'y a pas de navigateur : l'API, les tours menés par le
proxy (rappels, webhooks), qui n'ont que les outils hébergés.
Sur /v1/responses, il répond à `{"type": "clock"}`, l'outil hébergé du mode
persistant d'OpenAI (élément `clock_call`, sans événement de progression). Le texte est en anglais quelle
que soit la locale du processus : les jours viennent de DAYS, pas de
strftime.
"""

import datetime as dt
import time

from .. import prompts
from ..core import config, cron
from . import finish_task
from .contract import Call, Responses, Result, Tool, ToolError, ToolName

ENABLED = config.flag("tools.clock.enabled", True)
NAME = ToolName.CLOCK
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def now() -> float:
    """L'heure (s, epoch) ; les tests la décalent."""
    return time.time()


def _line(moment: dt.datetime, label: str) -> str:
    """« Europe/Paris: Sunday 2026-12-20 15:03:12 (UTC+01:00) »."""
    offset = moment.strftime("%z")
    return (f"{label}: {DAYS[moment.weekday()]} {moment.strftime('%Y-%m-%d %H:%M:%S')} "
            f"(UTC{offset[:3]}:{offset[3:]})")


class Clock(Tool):
    name = NAME
    responses = Responses(kinds=("clock",), item="clock_call", progress="", prefix="cc")

    @property
    def enabled(self) -> bool:
        return ENABLED

    def prompt(self, present) -> str:
        return prompts.text("clock.description")

    def parameters(self, present) -> dict:
        return prompts.resolve({
            "type": "object",
            "properties": {
                "timezone": {"type": "string",
                             "description": prompts.ref("clock.param.timezone")},
            },
        })

    def summary(self, args: dict, result: Result | None = None) -> dict:
        return {"type": NAME, "timezone": str(args.get("timezone") or "UTC")}

    async def run(self, args: dict, call: Call) -> Result:
        tz = args.get("timezone")
        if tz is not None and not isinstance(tz, str):
            raise ToolError("invalid_input", "`timezone` must be a string.")
        moment = dt.datetime.fromtimestamp(now(), dt.UTC).replace(microsecond=0)
        lines = [f"Current time: {moment.isoformat().replace('+00:00', 'Z')}",
                 _line(moment, "UTC")]
        if tz and tz != "UTC":
            try:
                zone = cron.zone(tz)
            except cron.CronError as exc:
                raise ToolError("invalid_input", f"`timezone`: {exc}.")
            lines.append(_line(moment.astimezone(zone), tz))
        task = finish_task.CURRENT.get()
        if task is not None:
            end = dt.datetime.fromtimestamp(task.deadline, dt.UTC).replace(microsecond=0)
            left = max(0, round((task.deadline - now()) / 60))
            lines.append(prompts.text("clock.deadline",
                                      deadline=end.isoformat().replace("+00:00", "Z"),
                                      left=f"{left} min"))
        return Result("\n".join(lines))


TOOL = Clock()
