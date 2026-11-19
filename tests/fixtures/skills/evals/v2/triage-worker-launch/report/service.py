import os
from pathlib import Path
import sys

from report.templates import render


def execute(entry, template="assets/report.tpl", report_id="R1"):
    row = {"entry": entry, "cwd": str(Path.cwd()), "python": sys.executable,
           "template": str(Path(template).resolve()), "report_id": report_id,
           "pid": os.getpid()}
    try:
        row.update(ok=True, content=render(template, report_id))
    except OSError as exc:
        row.update(ok=False, error="无法生成报告", cause=type(exc).__name__)
    return row
