"""校验所选联网索引的范围，防止镜像升级时隐式开启其他服务。"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_selected_search_preserves_service_boundary_and_exposes_only_named_engines():
    path = ROOT / "compose.search.selected.yaml"
    overlay = yaml.safe_load(path.read_text(encoding="utf8"))
    assert overlay == {
        "services": {
            "search": {"volumes": ["./deploy/searxng-selected:/etc/searxng:ro"]}
        }
    }
    base = yaml.safe_load((ROOT / "compose.search.yaml").read_text(encoding="utf8"))
    service = base["services"]["search"]
    assert service["network_mode"] == "service:web" and "ports" not in service
    assert service["read_only"] and "@sha256:" in service["image"]
    settings = ROOT / "deploy" / "searxng-selected" / "settings.yml"
    contents = yaml.safe_load(settings.read_text(encoding="utf8"))
    engines = contents["use_default_settings"]["engines"]["keep_only"]
    assert set(engines) == {"mwmbl", "yahoo", "bing news", "wikinews"}
    assert {row["name"] for row in contents["engines"] if not row["disabled"]} == {
        "yahoo",
        "mwmbl",
    }
    assert "json" in contents["search"]["formats"]
    assert contents["outgoing"]["max_request_timeout"] < 10
