"""跨连接的偏好修改按用户发出顺序生效，慢响应仍能正常保存。"""

import asyncio
import secrets

import pytest

from .test_assistant import reply
from .test_service import A, B, C, auth, client, make_app


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("delete", {}),
        ("patch", {"general": {"length": "详细", "format": "表格"}}),
        ("clear_key", {"general": {"format": "表格"}}),
        ("chat", {"general": {"length": "详细", "format": "表格"}}),
        ("reset", {"general": {"format": "表格"}}),
        ("forget", {}),
    ],
)
async def test_later_change_beats_slow_reply(tmp_path, operation, expected):
    started, proceed = asyncio.Event(), asyncio.Event()
    group = secrets.token_hex(6)

    async def delayed(_):
        started.set()
        await proceed.wait()
        return reply("slow")

    one = make_app(tmp_path, delayed, group=group)
    peer = make_app(tmp_path, lambda _: reply("fast"), group=group)
    async with client(one) as first, client(peer) as other:
        prefs = "/v1/preferences"
        if operation in {"chat", "patch"}:
            await other.patch(
                prefs,
                headers=auth(),
                json={"scope": "general", "changes": {"length": "详细"}},
            )
        data = {"message": "以后回答简洁，用表格", "search": "off"}
        task = asyncio.create_task(first.post("/v1/chat", headers=auth(), json=data))
        try:
            await asyncio.wait_for(started.wait(), 5)
            if operation == "delete":
                out = await other.delete(prefs, headers=auth())
            elif operation in {"patch", "clear_key"}:
                length = "详细" if operation == "patch" else None
                out = await other.patch(
                    prefs,
                    headers=auth(),
                    json={"scope": "general", "changes": {"length": length}},
                )
            else:
                change = {
                    "chat": "以后回答详细",
                    "reset": "忘记我的回答长度偏好",
                    "forget": "忘记所有偏好",
                }[operation]
                out = await other.post(
                    "/v1/chat",
                    headers=auth(),
                    json={"message": change, "search": "off"},
                )
            assert out.is_success
        finally:
            proceed.set()
            result = await task
        assert result.status_code == 200 and result.json()["answer"] == "slow"
        assert (await other.get(prefs, headers=auth())).json() == expected
        fresh = await first.post(
            "/v1/chat", headers=auth(), json={"message": "以后回答简洁"}
        )
        assert fresh.status_code == 200
        assert (await other.get(prefs, headers=auth())).json()["general"][
            "length"
        ] == "简洁"


async def test_delete_suppresses_pending_signals_only_for_owner(tmp_path):
    waiting = {key: asyncio.Event() for key in (A, B, C)}
    proceed = asyncio.Event()
    group = secrets.token_hex(6)

    def delayed(key):
        async def respond(_):
            waiting[key].set()
            await proceed.wait()
            return reply("slow")

        return respond

    async def submit(key):
        async with client(make_app(tmp_path, delayed(key), group=group)) as conn:
            return await conn.post(
                "/v1/chat", headers=auth(key), json={"message": "请更简短一点"}
            )

    async with client(make_app(tmp_path, lambda _: reply("ok"), group=group)) as peer:
        tasks = [asyncio.create_task(submit(key)) for key in waiting]
        try:
            await asyncio.wait_for(
                asyncio.gather(*(v.wait() for v in waiting.values())), 5
            )
            assert (await peer.delete("/v1/preferences", headers=auth())).is_success
        finally:
            proceed.set()
            replies = await asyncio.gather(*tasks)
        assert all(r.is_success for r in replies)
        for key in (A, B, C):
            await peer.post(
                "/v1/chat", headers=auth(key), json={"message": "请更简短一点"}
            )
            actual = (await peer.get("/v1/preferences", headers=auth(key))).json()
            assert actual == ({} if key == A else {"general": {"length": "简洁"}})


@pytest.mark.parametrize("cleanup", ["release", "expire"])
def test_cancelled_lease_cannot_suppress_a_new_request(tmp_path, cleanup, monkeypatch):
    import os
    import time

    from sqlalchemy import select

    from mewcode.web.store import (
        Answer,
        Chat,
        Owner,
        PreferenceGuard,
        ServiceError,
        Store,
    )

    db = os.getenv("MEW_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'leases.db'}"
    store = Store(db, rpm=30, concurrency=3)
    user = Owner(secrets.token_hex(8), "me")
    msg = Chat(message="以后简洁回答")
    old = store.reserve(user, msg)
    store.forget(user)

    def markers():
        with store.session() as session:
            return list(
                session.scalars(
                    select(PreferenceGuard.fields).where(PreferenceGuard.owned(user))
                )
            )

    assert markers() == [["*/*"]]
    if cleanup == "release":
        store.release(old)
    else:
        from mewcode.web import store as service

        future = time.time() + 181

        class Clock:
            @staticmethod
            def time():
                return future

        monkeypatch.setattr(service, "time", Clock)
    fresh = store.reserve(user, msg)
    assert not markers()
    assert fresh.nonce != old.nonce
    with pytest.raises(ServiceError):
        store.finish(old, msg, Answer(answer="old"))
    store.finish(fresh, msg, Answer(answer="new"))
    assert store.preferences(user)["general"]["length"] == "简洁"
    store.engine.dispose()
