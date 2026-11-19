"""T3 严格范围、并发提交与降级的行为验收；禁止访问网络。"""

import xml.etree.ElementTree as ET

import pytest

from mewcode.agent.events import ToolCallEnd, ToolCallStart
from mewcode.compaction.estimate import TokenEstimator
from mewcode.compaction.offload import Offloader
from mewcode.compaction.summarize import Summarizer
from mewcode.context.runtime import StateTracker
from mewcode.context.state import StateChanges
from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore
from mewcode.providers.base import (
    Done, Provider, ToolCallDone, ToolResultBlock, ToolUseBlock,
)
from mewcode.tools.base import ToolResult
from test_compaction_snapshot import _tail


class CandidateProvider(Provider):
    """只隔离远程响应，其余使用真实运行时、历史与磁盘存储。"""

    def __init__(self, *, state=None, changes=None, before_return=None):
        self.state = state or {}
        self.changes = changes or []
        self.before_return = before_return
        self.calls = 0
        self.prompt = ''

    async def stream(self, messages, *, system=None, tools=None):
        self.calls += 1
        self.prompt = messages[0].content
        if self.before_return is not None:
            await self.before_return()
        yield ToolCallDone('contract', 'update_contract', {
            'contract_changes': self.changes,
        })
        yield ToolCallDone('state', 'update_state', {
            'summary': '范围内待办已整理。', 'state_changes': self.state,
        })
        yield Done('tool_calls', {'input_tokens': 100, 'output_tokens': 20})


def conversation():
    conv = Conversation()
    conv.add('user', '只允许修改 auth.py，必须保留接口。')
    for message in _tail():
        conv.add(message.role, message.content)
    return conv


async def compact(tmp_path, conv, tracker, provider):
    return await Summarizer(tmp_path).compact(
        conv, provider, Offloader(tmp_path),
        TokenEstimator('openai', 200_000, 4096), tracker=tracker,
    )


async def record(tracker, tmp_path, call_id):
    await tracker.observe(ToolCallStart(
        call_id, 'read_file', {'path': 'auth.py'},
    ), tmp_path)
    await tracker.observe(ToolCallEnd(
        call_id, 'read_file', ToolResult('原始工具结果'),
    ), tmp_path)
    return tracker.take_evidence(call_id)


def snapshot(conv):
    text = conv.messages[0].content[0].text
    start = text.index('<context-snapshot')
    end = text.index('</context-snapshot>') + len('</context-snapshot>')
    return ET.fromstring(text[start:end])


@pytest.mark.asyncio
async def test_snapshot_does_not_include_retained_tail_evidence(tmp_path):
    tracker = StateTracker(tmp_path, 'task', 'main')
    ref = await record(tracker, tmp_path, 'tail-call')
    conv = conversation()
    conv.add('assistant', [ToolUseBlock('tail-call', 'read_file', {})])
    conv.add_tool_results([ToolResultBlock(
        'tail-call', '原始工具结果', evidence_id=ref.id,
    )])

    await compact(tmp_path, conv, tracker, CandidateProvider())

    assert snapshot(conv).find('evidence-index').attrib['total'] == '0'
    assert ref.id in {evidence.id for evidence in tracker.state.evidence}


@pytest.mark.asyncio
async def test_candidate_cannot_mark_verified_using_tail_evidence(tmp_path):
    tracker = StateTracker(tmp_path, 'task', 'main')
    ref = await record(tracker, tmp_path, 'tail-call')
    conv = conversation()
    conv.add('assistant', [ToolUseBlock('tail-call', 'read_file', {})])
    conv.add_tool_results([ToolResultBlock(
        'tail-call', '原始工具结果', evidence_id=ref.id,
    )])
    provider = CandidateProvider(state={'items': [{
        'id': 'auth', 'text': '接口已验证', 'status': 'verified',
        'evidence_ids': [ref.id],
    }]})

    await compact(tmp_path, conv, tracker, provider)

    assert tracker.state.items == ()
    assert tracker.snapshot_boundary is None
    assert '只允许修改 auth.py' in conv.messages[0].content[0].text
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_semantic_change_during_summary_keeps_new_state_and_history(
    tmp_path,
):
    tracker = StateTracker(tmp_path, 'task', 'main')
    conv = conversation()
    original = conv.messages

    async def change_state():
        await tracker.update_state(
            StateChanges(phase='用户确认后验证'),
            expected_revision=tracker.state.revision, cwd=tmp_path,
        )

    provider = CandidateProvider(
        state={'phase': '旧候选'}, before_return=change_state,
    )
    await compact(tmp_path, conv, tracker, provider)

    assert tracker.state.phase == '用户确认后验证'
    assert conv.messages == original
    assert tracker.snapshot_boundary is None


@pytest.mark.asyncio
async def test_changed_prefix_during_summary_is_not_overwritten(tmp_path):
    tracker = StateTracker(tmp_path, 'task', 'main')
    conv = conversation()

    async def replace_source():
        conv.messages[0].content = '用户已将任务改为只读检查，不允许修改。'

    provider = CandidateProvider(before_return=replace_source)
    await compact(tmp_path, conv, tracker, provider)

    assert conv.messages[0].content == '用户已将任务改为只读检查，不允许修改。'
    assert tracker.snapshot_boundary is None


@pytest.mark.asyncio
async def test_fact_append_during_summary_merges_live_state_without_leaking(
    tmp_path,
):
    tracker = StateTracker(tmp_path, 'task', 'main')
    conv = conversation()

    async def observe_later_fact():
        await record(tracker, tmp_path, 'later-call')

    provider = CandidateProvider(
        state={'phase': '实现中'}, before_return=observe_later_fact,
    )
    await compact(tmp_path, conv, tracker, provider)

    assert tracker.state.phase == '实现中'
    assert len(tracker.state.evidence) == 1
    assert snapshot(conv).find('evidence-index').attrib['total'] == '0'


@pytest.mark.asyncio
async def test_truncated_summary_does_not_claim_complete_coverage(tmp_path):
    tracker = StateTracker(tmp_path, 'task', 'main')
    conv = Conversation()
    conv.add('user', '开头记录' + '甲' * 90000)
    conv.add('user', '必须完整保留这一条中间用户要求。')
    conv.add('assistant', '乙' * 90000)
    for message in _tail():
        conv.add(message.role, message.content)
    provider = CandidateProvider()

    await compact(tmp_path, conv, tracker, provider)

    assert '省略' in provider.prompt
    assert tracker.snapshot_boundary is None or (
        tracker.snapshot_boundary['coverage'] != 'complete'
    )
    assert '必须完整保留这一条中间用户要求。' in str(conv.messages)


@pytest.mark.asyncio
async def test_save_failure_keeps_new_snapshot_in_memory_and_warns(
    tmp_path, monkeypatch,
):
    tracker = StateTracker(tmp_path, 'task', 'main')
    conv = conversation()

    def fail_save(*args, **kwargs):
        raise OSError('模拟磁盘不可写')

    monkeypatch.setattr(tracker.store, 'save_context', fail_save)
    summarizer = Summarizer(tmp_path)
    await summarizer.compact(
        conv, CandidateProvider(state={'phase': '实现中'}),
        Offloader(tmp_path), TokenEstimator('openai', 200_000, 4096),
        tracker=tracker,
    )

    assert tracker.state.phase == '实现中'
    assert snapshot(conv).findtext('working-state/phase') == '实现中'
    assert '未保存' in conv.messages[0].content[0].text


@pytest.mark.asyncio
async def test_message_sources_survive_compaction_and_jsonl_resume(tmp_path):
    conv = conversation()
    store = SessionStore(tmp_path)
    store.bind(conv)
    store.new_session()
    store.history_rebuilt()
    first_id = conv.messages[0].message_id
    retained_id = conv.messages[1].message_id
    tracker = StateTracker(tmp_path, 'task', 'main')

    await compact(tmp_path, conv, tracker, CandidateProvider())
    loaded, _, _ = store.load_path(store._file)
    resumed = Conversation()
    resumed.replace_range(0, 0, loaded)
    resumed.add('user', '现在只修改 auth.py 中的校验函数。')

    assert resumed.messages[1].message_id == retained_id
    assert resumed.messages[-1].message_id != first_id
    assert len({m.message_id for m in resumed.messages}) == len(loaded) + 1


@pytest.mark.asyncio
async def test_restore_keeps_boundary_projection_separate_from_live_facts(
    tmp_path,
):
    tracker = StateTracker(tmp_path, 'task', 'main')
    conv = conversation()
    await compact(tmp_path, conv, tracker, CandidateProvider(
        state={'phase': '实现中'},
    ))
    await record(tracker, tmp_path, 'after-boundary')

    restored = StateTracker(tmp_path, 'task', 'main')
    assert await restored.restore_context(cwd=tmp_path)

    assert len(restored.state.evidence) == 1
    root = ET.fromstring(restored.render_snapshot())
    assert root.find('evidence-index').attrib['total'] == '0'
    assert root.findtext('working-state/phase') == '实现中'


@pytest.mark.asyncio
async def test_usage_anchor_matches_offloaded_request(tmp_path):
    from mewcode.agent.loop import AgentLoop
    from mewcode.compaction import Compactor
    from mewcode.providers.base import TextDelta
    from mewcode.tools.base import ToolContext
    from mewcode.tools.registry import ToolRegistry

    class ReplyProvider(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            yield TextDelta('完成')
            yield Done('end_turn', {'input_tokens': 45678})

    conv = Conversation()
    conv.add('user', '检查结果')
    for index in range(3):
        conv.add_tool_results([ToolResultBlock(str(index), '甲' * 20000)])
    compactor = Compactor(tmp_path, 'openai', 200000, 4096)
    compactor.estimator.observe({'input_tokens': 110000}, 0)
    loop = AgentLoop(
        ReplyProvider(), ToolRegistry(), ToolContext(cwd=tmp_path),
        compactor=compactor,
    )
    _ = [event async for event in loop.run(conv, system='s', tools=[])]
    view = compactor.offloader.apply_view(conv.messages, 0, 200000)

    estimate = compactor.estimator.estimate_request(view, system='s', tools=[])
    assert estimate == 45678 + 1


@pytest.mark.asyncio
async def test_three_compactions_merge_user_correction_and_keep_other_rules(
    tmp_path,
):
    conv = Conversation()
    conv.add('user', '只允许修改 auth.py。')
    conv.add('user', '必须保留原有接口。')
    for message in _tail():
        conv.add(message.role, message.content)
    tracker = StateTracker(tmp_path, 'task', 'main')
    provider = CandidateProvider(changes=[
        {'source_id': 'msg-0', 'changes': [{
            'operation': 'add', 'kind': 'scope',
            'text': '只允许修改 auth.py。', 'source_quote': '只允许修改 auth.py。',
        }]},
        {'source_id': 'msg-1', 'changes': [{
            'operation': 'add', 'kind': 'prohibition',
            'text': '必须保留原有接口。', 'source_quote': '必须保留原有接口。',
        }]},
    ])
    await compact(tmp_path, conv, tracker, provider)
    old_scope = next(
        r for r in tracker.contract.requirements if r.kind == 'scope'
    )
    correction = '范围调整为只允许修改 auth.py 和 tests/auth.py。'
    conv.add('user', correction)
    correction_id = conv.messages[-1].message_id
    for message in _tail():
        conv.add(message.role, message.content)

    await compact(tmp_path, conv, tracker, CandidateProvider(changes=[{
        'source_id': correction_id, 'changes': [{
            'operation': 'replace', 'target_id': old_scope.id, 'kind': 'scope',
            'text': correction, 'source_quote': correction,
        }],
    }]))
    store = SessionStore(tmp_path)
    store.bind(conv)
    store.new_session()
    store.history_rebuilt()
    loaded, _, _ = store.load_path(store._file)
    resumed = Conversation()
    resumed.replace_range(0, 0, loaded)
    restored = StateTracker(tmp_path, 'task', 'main')
    await restored.restore_context(cwd=tmp_path)
    resumed.add('user', '另外必须补充回归测试。')
    added_id = resumed.messages[-1].message_id
    for message in _tail():
        resumed.add(message.role, message.content)
    await compact(tmp_path, resumed, restored, CandidateProvider(changes=[{
        'source_id': added_id, 'changes': [{
            'operation': 'add', 'kind': 'acceptance',
            'text': '必须补充回归测试。', 'source_quote': '必须补充回归测试。',
        }],
    }]))

    active = [
        r.text for r in restored.contract.requirements if r.status == 'active'
    ]
    assert set(active) == {correction, '必须保留原有接口。', '必须补充回归测试。'}
    assert next(r for r in restored.contract.requirements
                if r.id == old_scope.id).status == 'superseded'
    assert correction_id != added_id
    assert '只允许修改 auth.py 和 tests/auth.py' in snapshot(resumed).findtext(
        "contract/requirement[@kind='scope']",
    )


@pytest.mark.asyncio
async def test_save_failure_emits_warning_and_preserves_old_disk_snapshot(
    tmp_path, monkeypatch,
):
    from mewcode.agent.events import AgentDone, StateWarning
    from mewcode.agent.loop import AgentLoop
    from mewcode.compaction import Compactor
    from mewcode.context.policy import SummaryCandidate
    from mewcode.tools.base import ToolContext
    from mewcode.tools.registry import ToolRegistry

    class SummaryAndReply(CandidateProvider):
        async def stream(self, messages, *, system=None, tools=None):
            if tools and tools[0].name == 'update_contract':
                async for event in super().stream(
                    messages, system=system, tools=tools,
                ):
                    yield event
            else:
                yield Done('end_turn', None)

    tracker = StateTracker(tmp_path, 'task', 'main')
    await tracker.apply_summary_candidate(
        SummaryCandidate('旧摘要', {}, StateChanges(phase='旧状态')),
        sources={}, boundary={'through_message': 'old'}, cwd=tmp_path,
    )
    previous = tracker.store.context_path.read_bytes()

    def fail_save(*args):
        raise OSError('模拟磁盘不可写')

    monkeypatch.setattr(tracker.store, 'save_context', fail_save)
    conv = Conversation()
    conv.add('user', '旧内容' * 30000)
    for message in _tail():
        conv.add(message.role, message.content)
    loop = AgentLoop(
        SummaryAndReply(state={'phase': '实现中'}), ToolRegistry(),
        ToolContext(cwd=tmp_path), state_tracker=tracker,
        compactor=Compactor(tmp_path, 'openai', 50000, 4096),
    )
    events = [event async for event in loop.run(conv, system='s', tools=[])]

    assert events[-1] == AgentDone('completed')
    assert tracker.store.context_path.read_bytes() == previous
    assert any(
        isinstance(e, StateWarning) and '未保存' in e.message for e in events
    )
    assert snapshot(conv).findtext('working-state/phase') == '实现中'


def test_legacy_jsonl_source_ids_are_stable_and_keep_environment_baseline(
    tmp_path,
):
    from mewcode.context.evidence import capture_repository
    from mewcode.memory.session import history_digest
    from mewcode.providers.base import Message

    store = SessionStore(tmp_path)
    # 直接写入没有内部 ID 的旧版消息协议。
    store.new_session()
    store.message_added(Message('user', '旧版用户要求'))
    first, _, _ = store.load_path(store._file)
    second, _, _ = store.load_path(store._file)
    assert first[0].message_id is not None
    assert first[0].message_id == second[0].message_id
    assert history_digest(first) == history_digest([Message('user', '旧版用户要求')])
    conv = Conversation()
    conv.replace_range(0, 0, first)
    store.bind(conv)
    assert store.save_environment(capture_repository(tmp_path))
    assert store.load_environment(store._file) is not None
    # 旧合同可能仍引用 msg-0；新消息不能重用这个历史编号。
    conv.add('user', '旧档恢复后的新要求')
    assert conv.messages[-1].message_id != 'msg-0'


@pytest.mark.asyncio
async def test_boundary_evidence_survives_next_compaction_and_resume(tmp_path):
    tracker = StateTracker(tmp_path, 'task', 'main')
    ref = await record(tracker, tmp_path, 'old-call')
    conv = Conversation()
    conv.add('user', '检查 auth.py。')
    conv.add('assistant', [ToolUseBlock('old-call', 'read_file', {})])
    conv.add_tool_results([ToolResultBlock(
        'old-call', '原始工具结果', evidence_id=ref.id,
    )])
    for message in _tail():
        conv.add(message.role, message.content)
    await compact(tmp_path, conv, tracker, CandidateProvider())
    for message in _tail():
        conv.add(message.role, message.content)
    await compact(tmp_path, conv, tracker, CandidateProvider())

    restored = StateTracker(tmp_path, 'task', 'main')
    await restored.restore_context(cwd=tmp_path)
    root = ET.fromstring(restored.render_snapshot())
    assert root.find('evidence-index').attrib['total'] == '1'
    assert root.find('evidence-index/evidence').attrib['id'] == ref.id
    assert restored.evidence_store.read_evidence(ref.id).content == '原始工具结果'


def test_provider_payloads_exclude_internal_message_id():
    from mewcode.agent.loop import _with_reminder
    from mewcode.providers.anthropic import _serialize as anthropic
    from mewcode.providers.openai import _serialize as openai
    from mewcode.providers.base import Message

    message = Message('user', '检查文件', message_id='msg-private-123')
    assert openai(message) == [{'role': 'user', 'content': '检查文件'}]
    assert anthropic(message) == {'role': 'user', 'content': '检查文件'}
    view = _with_reminder([message], '原有提醒')
    assert view[0].message_id == 'msg-private-123'
    assert 'msg-private-123' not in str(openai(view[0]))
    assert 'msg-private-123' not in str(anthropic(view[0]))

