"""编程助手复用多租户后端的实时网页检索，只发送经校验的查询选项。"""

from __future__ import annotations

import json
from datetime import datetime

import httpx
from pydantic import Field, field_validator

from mewcode.config import WebSearchConfig
from mewcode.tools.base import ToolResult
from mewcode.tools.registry import MAX_BYTES
from mewcode.web.research import Query, Report, SearchOptions, canonical
from mewcode.web.sources import read_json


class OnlineSearchParams(SearchOptions):
    query: str = Field(description="一条用于实时联网的公开查询，不得包含隐私或密钥")
    limit: int = Field(default=5, alias="max_results", ge=1, le=10)

    @field_validator("query")
    @classmethod
    def _query(cls, value: str) -> str:
        return Query(queries=[value]).queries[0]


def _feedback(payload: dict, request: Query) -> ToolResult:
    if not {"retrieved_at", "calls", "sources", "attempts"} <= payload.keys():
        raise ValueError("缺少检索记录")
    report = Report.model_validate(payload)
    if report.queries != request.queries or not 0 <= report.calls <= 12:
        raise ValueError("检索回执与请求不一致")
    if datetime.fromisoformat(report.retrieved_at).utcoffset() is None:
        raise ValueError("检索时间缺少时区")
    if any(
        not item.excerpt.strip() or item.id != f"S{index}" or item.matched != [1]
        for index, item in enumerate(report.sources, 1)
    ):
        raise ValueError("来源摘要、子查询或编号无效")
    if len(report.sources) + len(report.links) > request.limit:
        raise ValueError("超过返回条数")
    for item in [*report.sources, *report.links]:
        link = canonical(item.url)
        if (
            not link
            or link[1] != item.host
            or (
                request.domains
                and not any(
                    item.host == d or item.host.endswith("." + d)
                    for d in request.domains
                )
            )
        ):
            raise ValueError("不符合域名限制")
    if report.sources and not (report.attempts and report.calls):
        raise ValueError("缺少上游访问记录")

    data = report.model_dump()
    data["provider"] = "mewcode"
    data["results"] = data.pop("sources")
    for result in data["results"]:
        result["snippet"] = result.pop("excerpt")
        result["published_at"] = result.pop("published")
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode()) > MAX_BYTES:
        raise ValueError("检索回执过长")
    return ToolResult(text, is_error=report.unavailable or report.calls == 0)


async def online_search(config: WebSearchConfig, text: str, **options) -> ToolResult:
    try:
        query = Query(queries=[text], **options)
        async with httpx.AsyncClient(trust_env=False, timeout=35.0) as client:
            payload = await read_json(
                client,
                "POST",
                config.base_url + "/v1/search",
                json=query.model_dump(),
                headers={"Authorization": f"Bearer {config.api_key}"},
            )
        return _feedback(payload, query)
    except httpx.HTTPStatusError as error:
        code = error.response.status_code
        return ToolResult(
            f"联网搜索服务返回 HTTP {code}，本次未取得结果", is_error=True
        )
    except httpx.HTTPError:
        return ToolResult("联网搜索连接失败或超时", is_error=True)
    except (ValueError, TypeError):
        return ToolResult("联网搜索查询或响应无效", is_error=True)
