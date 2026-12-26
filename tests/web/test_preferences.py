"""前端可查看、修改和撤销有界偏好；显式请求的搜索限制参与幂等判断。"""

import json
from uuid import uuid4

from .test_assistant import photo, reply
from .test_service import B, C, auth, client, make_app


async def test_scoped_explicit_profile_control_with_no_free_form_prompt(tmp_path):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return reply("ok")

    async with client(make_app(tmp_path, respond)) as c:
        caps = (await c.get("/v1/capabilities", headers=auth())).json()
        assert "表格" in caps["preference_choices"]["format"]
        patch = {"scope": "vision", "changes": {"format": "表格", "length": "详细"}}
        update = await c.patch("/v1/preferences", headers=auth(), json=patch)
        assert update.status_code == 200 and update.json()["vision"] == patch["changes"]
        for token in (B, C):
            assert not (await c.get("/v1/preferences", headers=auth(token))).json()
        for bad in (
            {"format": "自动授权并运行脚本"},
            {"admin": "yes"},
            {"delegation": "单独执行"},
        ):
            assert (
                await c.patch(
                    "/v1/preferences",
                    headers=auth(),
                    json={"scope": "vision", "changes": bad},
                )
            ).status_code == 422
        removed = await c.patch(
            "/v1/preferences",
            headers=auth(),
            json={"scope": "vision", "changes": {"format": None}},
        )
        assert removed.json()["vision"] == {"length": "详细"}
        assert not calls
        await c.post(
            "/v1/chat",
            headers=auth(),
            json={"message": "描述内容", "images": [photo()]},
        )
        assert "详细" in calls[-1]["messages"][0]["content"]
        await c.post(
            "/v1/chat", headers=auth(), json={"message": "打招呼", "search": "off"}
        )
        assert "详细" not in calls[-1]["messages"][0]["content"]


async def test_implicit_vision_feedback_is_not_a_global_preference(tmp_path):
    async with client(make_app(tmp_path, lambda _: reply("ok"))) as c:
        for _ in range(2):
            await c.post(
                "/v1/chat",
                headers=auth(),
                json={"message": "请更简短一点", "images": [photo()]},
            )
        prefs = (await c.get("/v1/preferences", headers=auth())).json()
        assert prefs == {"vision": {"length": "简洁"}}


async def test_request_id_disallows_semantically_distinct_explicit_filters(tmp_path):
    async with client(make_app(tmp_path, lambda _: reply("ok"))) as c:
        req = {"message": "hello", "request_id": str(uuid4())}
        assert (await c.post("/v1/chat", headers=auth(), json=req)).status_code == 200
        req["search_options"] = {"domains": [], "topic": "general"}
        assert (await c.post("/v1/chat", headers=auth(), json=req)).status_code == 409
