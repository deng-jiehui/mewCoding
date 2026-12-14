"""信任授权只来自用户目录，项目文件不能自行授权。"""

from pathlib import Path

import yaml


def is_trusted_workspace(cwd: Path, home: Path) -> bool:
    source = home / ".mewcode" / "trusted-workspaces.yaml"
    try:
        config = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return False
    paths = config.get("workspaces") if isinstance(config, dict) else None
    if not isinstance(paths, list):
        return False
    root = cwd.resolve()
    for entry in paths:
        if not isinstance(entry, str):
            continue
        try:
            candidate = Path(entry).expanduser()
            if candidate.is_absolute() and candidate.resolve() == root:
                return True
        except (OSError, RuntimeError, ValueError):
            continue
    return False
