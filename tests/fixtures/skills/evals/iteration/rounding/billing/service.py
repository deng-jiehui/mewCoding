"""无状态请求入口。"""

from decimal import getcontext
import os

from .core import MODES, integer


def handle(request):
    if "mode" in request:
        getcontext().rounding = MODES[request["mode"]]
    return {"entry": "request", "pid": os.getpid(), "request": request,
            "rounding": getcontext().rounding,
            "result": integer(request["amount"])}
