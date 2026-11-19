"""配置加载与统一校验。"""

import json
from pathlib import Path


DEFAULTS = {"timeout": 30}


def load(path=None):
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}


def resolve(project, overrides):
    result = {**DEFAULTS, **project, **overrides}
    value = result["timeout"]
    if type(value) is not int or value <= 0:
        raise ValueError("timeout 必须是正整数")
    return result
