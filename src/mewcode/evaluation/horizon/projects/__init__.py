"""任务清单。开发集可调试，保留集仅用于冻结后对照。"""

from . import inventory, routes, telemetry

PROJECTS = (
    inventory.TASK,
    telemetry.TASK,
    routes.TASK,
)
