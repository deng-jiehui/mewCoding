"""任务清单。开发集可调试，保留集仅用于冻结后对照。"""

from . import (
    catalog,
    inventory,
    invoice,
    notebook,
    occupancy,
    patchset,
    podium,
    routes,
    scheduler,
    telemetry,
)

PROJECTS = (
    inventory.TASK,
    telemetry.TASK,
    routes.TASK,
    invoice.TASK,
    scheduler.TASK,
    catalog.TASK,
    notebook.TASK,
    patchset.TASK,
    occupancy.TASK,
    podium.TASK,
)
