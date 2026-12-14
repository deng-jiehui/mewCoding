"""配置加载/校验单测。"""

import pytest

from mewcode.config import find_config_path, load_config
from mewcode.errors import ConfigError

_BASE = "protocol: openai\nmodel: gpt-4o\nbase_url: https://api.openai.com/v1\napi_key: k\n"


def write(tmp_path, text: str, name: str = "mewcode.yaml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_load_minimal(tmp_path):
    cfg = load_config(write(tmp_path, _BASE))
    assert cfg.protocol == "openai"
    assert cfg.model == "gpt-4o"
    assert cfg.max_tokens == 8192
    assert cfg.thinking_budget == 0
    assert cfg.request_timeout == 120.0
    assert cfg.web_search is None


def test_base_url_trailing_slash_stripped(tmp_path):
    cfg = load_config(write(tmp_path, _BASE.replace("v1\n", "v1/\n")))
    assert cfg.base_url == "https://api.openai.com/v1"


def test_worktrees_section(tmp_path):
    """worktrees 段映射进 Config；缺省为空 dict。"""
    cfg = load_config(write(tmp_path, _BASE))
    assert cfg.worktrees == {}
    p = write(
        tmp_path,
        _BASE + "worktrees:\n  link_dirs: [node_modules]\n"
        "  max_age_hours: 48\n",
    )
    cfg = load_config(p)
    assert cfg.worktrees["link_dirs"] == ["node_modules"]
    assert cfg.worktrees["max_age_hours"] == 48


def test_env_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_KEY", "secret")
    p = write(tmp_path, _BASE.replace("api_key: k", "api_key: ${MY_KEY}"))
    assert load_config(p).api_key == "secret"


def test_env_undefined(tmp_path):
    p = write(tmp_path, _BASE.replace("api_key: k", "api_key: ${NOPE_VAR}"))
    with pytest.raises(ConfigError, match="NOPE_VAR"):
        load_config(p)


def test_web_search_uses_provider_key(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "search-test-key")
    cfg = load_config(write(tmp_path, _BASE + "web_search: {}\n"))
    assert cfg.web_search.provider == "deepseek"
    assert cfg.web_search.api_key == "search-test-key"
    assert cfg.api_key == "k"
    assert "search-test-key" not in repr(cfg)


def test_web_search_explicit_tavily_key(tmp_path, monkeypatch):
    monkeypatch.setenv("ALTERNATE_SEARCH_KEY", "search-test-key")
    cfg = load_config(write(tmp_path, _BASE + (
        "web_search:\n  provider: tavily\n  api_key: ${ALTERNATE_SEARCH_KEY}\n"
    )))
    assert cfg.web_search.provider == "tavily"
    assert cfg.web_search.api_key == "search-test-key"


def test_web_search_disabled(tmp_path):
    assert load_config(write(tmp_path, _BASE + "web_search: false\n")).web_search is None


def test_web_search_invalid_provider(tmp_path):
    with pytest.raises(ConfigError, match=r"web_search\.provider"):
        load_config(write(tmp_path, _BASE + "web_search: {provider: unknown}\n"))


@pytest.mark.parametrize("field", ["protocol", "model", "base_url", "api_key"])
def test_missing_required_field(tmp_path, field):
    lines = [l for l in _BASE.strip().split("\n") if not l.startswith(field)]
    with pytest.raises(ConfigError, match=field):
        load_config(write(tmp_path, "\n".join(lines)))


def test_bad_protocol(tmp_path):
    p = write(tmp_path, _BASE.replace("openai", "xxx"))
    with pytest.raises(ConfigError, match="protocol"):
        load_config(p)


def test_thinking_budget_must_be_lt_max_tokens(tmp_path):
    p = write(tmp_path, _BASE + "thinking_budget: 9000\nmax_tokens: 8192\n")
    with pytest.raises(ConfigError, match="thinking_budget"):
        load_config(p)


def test_thinking_budget_ok(tmp_path):
    p = write(tmp_path, _BASE + "thinking_budget: 4096\n")
    assert load_config(p).thinking_budget == 4096


def test_find_path_order(tmp_path, monkeypatch):
    # --config 优先于 ./mewcode.yaml
    monkeypatch.chdir(tmp_path)
    local = write(tmp_path, _BASE)
    assert find_config_path(str(local)) == local
    assert find_config_path(None) == local


def test_find_path_not_found(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))  # 避免命中真实 ~/.mewcode
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "nohome"))
    with pytest.raises(ConfigError, match="找不到配置文件"):
        find_config_path(None)


def test_config_file_not_yaml_mapping(tmp_path):
    p = write(tmp_path, "- just\n- a\n- list\n")
    with pytest.raises(ConfigError):
        load_config(p)
