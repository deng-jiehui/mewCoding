"""评测网关的显式授权和最小请求账目，默认不发送远程请求。"""

from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from mewcode.config import Config

from .freeze import endpoint_type
from .runner import save


def option(parser):
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="允许向配置的 HTTPS 网关发送题目、临时工作区片段或检索证据，可能产生费用",
    )


def validate_model(cfg: Config, *, allow_remote: bool = False) -> str:
    url = urlsplit(cfg.base_url)
    kind = endpoint_type(cfg.base_url)
    if (
        cfg.protocol != "openai"
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or "\\" in url.netloc
        or any(c.isspace() for c in url.netloc)
        or (kind == "remote" and not (allow_remote and url.scheme == "https"))
    ):
        raise ValueError(
            "默认仅允许回环地址。远程需明确允许，使用无内嵌凭证的 HTTPS 地址"
        )
    return kind


class UsageJournal:
    """请求前先记一次。失败时不保存异常文本、请求和回复。"""

    def __init__(self, path):
        self.path = path
        self.records = []

    async def send(self, number, client, config, body):
        item = {"number": number, "status": "interrupted"}
        self.records.append(item)
        if self.path:
            save(self.path, self.records)
        try:
            reply = await client.post(
                config.base_url.rstrip("/") + "/chat/completions",
                json=body,
                headers={"Authorization": "Bearer " + config.api_key},
                follow_redirects=False,
            )
            item["status"] = f"http_{reply.status_code}"
            if reply.status_code == 200 and self.path:
                try:
                    data = reply.json()
                except ValueError:
                    data = {}
                usage = data.get("usage") if isinstance(data, dict) else None
                if isinstance(usage, dict):
                    for key, source in [
                        ("input_tokens", "prompt_tokens"),
                        ("output_tokens", "completion_tokens"),
                    ]:
                        value = usage.get(source)
                        if type(value) is int and value >= 0:
                            item[key] = value
            return reply
        except httpx.HTTPError as exc:
            item["status"] = type(exc).__name__
            raise
        finally:
            if self.path:
                save(self.path, self.records)


def verify_journal(records, requests):
    if len(records) != requests:
        raise ValueError("模型请求记录数量不符")
    for index, record in enumerate(records, 1):
        if (
            type(record.get("number")) is not int
            or record["number"] != index
            or record["status"] != "http_200"
            or set(record) - {"number", "status", "input_tokens", "output_tokens"}
            or any(
                type(record.get(key, 0)) is not int or record.get(key, 0) < 0
                for key in ("input_tokens", "output_tokens")
            )
        ):
            raise ValueError("请求记账状态、用量或编号异常")
