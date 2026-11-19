from pathlib import Path


def render(path, report_id):
    return Path(path).read_text(encoding="utf-8").replace("{{id}}", report_id)
