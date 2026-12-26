"""带引用的回答先校验，无检索时允许真实增量。"""

import json

import httpx
import pytest

from .test_service import auth, client, make_app


def chunks(stop):
    data = [
        {"choices": [{"delta": {"content": "你"}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": "好"}, "finish_reason": None}]},
    ]
    if stop:
        data.append({"choices": [{"delta": {}, "finish_reason": stop}]})
    stream = "".join(f"data: {json.dumps(evt)}\n\n" for evt in data)
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text=stream + "data: [DONE]\n\n",
    )


@pytest.mark.parametrize("finish", ["stop", "length", None])
async def test_stream_text_and_never_commit_incomplete_output(tmp_path, finish):
    def handler(request):
        assert json.loads(request.content)["stream"] is True
        return chunks(finish)

    async with client(make_app(tmp_path, handler)) as c:
        resp = await c.post(
            "/v1/chat/stream",
            headers=auth(),
            json={"message": "hello", "search": "off"},
        )
        events = [
            json.loads(line[5:])
            for line in resp.text.splitlines()
            if line.startswith("data:")
        ]
        assert [evt["text"] for evt in events if evt["stage"] == "delta"] == [
            "你",
            "好",
        ]
        if finish == "stop":
            assert events[-1]["stage"] == "done"
            assert events[-1]["data"]["answer"] == "你好"
        else:
            assert events[-1]["stage"] == "error"
            assert not (await c.get("/v1/conversations", headers=auth())).json()
