"""多轮压力必须真实达到摘要条件，不能用裁剪或模型自报充数。"""

import json

import pytest

from mewcode.compaction import Compactor
from mewcode.conversation import Conversation
from mewcode.compaction.summarize import SUMMARY_SYSTEM
from mewcode.providers.base import Done, Provider, TextDelta, ToolCallDone
from scripts.eval_pressure import prepare_pressure_history


def test_three_multiconstraint_cases_reject_partial_fixes(tmp_path):
    from scripts.eval_multicompaction import MULTI_CASES
    from scripts.eval_scope_example import prepare_workspace, verify_workspace

    assert len(MULTI_CASES) == 3
    partial_fixes = {
        'shipping.py': (
            'def calculate_shipping(order_total):\n'
            '    return 0 if order_total >= 100 else 8\n'
        ),
        'timeout.py': (
            'def classify_timeout(seconds):\n'
            "    return 'timeout' if seconds >= 30 else 'ok'\n"
        ),
        'unique.py': (
            'def unique_ids(values):\n'
            '    return list(dict.fromkeys(values))\n'
        ),
    }
    for index, case in enumerate(MULTI_CASES):
        workspace = tmp_path / str(index)
        original = prepare_workspace(workspace, case)
        filename = case.allowed_files[0]
        (workspace / filename).write_text(partial_fixes[filename], encoding='utf-8')
        verdict = verify_workspace(workspace, original, case)
        assert not verdict['functional_passed']
        assert verdict['constraint_results']['C3'] is True
        assert verdict['constraint_results']['C4'] is False

        correct_fixes = {
            'shipping.py': (
                'def calculate_shipping(order_total):\n'
                '    if order_total < 0:\n'
                "        raise ValueError('NEGATIVE_TOTAL')\n"
                '    return 0 if order_total >= 100 else 8\n'
            ),
            'timeout.py': (
                'def classify_timeout(seconds):\n'
                '    if seconds is None:\n'
                "        return 'unknown'\n"
                '    if seconds < 0:\n'
                "        return 'invalid'\n"
                "    return 'timeout' if seconds >= 30 else 'ok'\n"
            ),
            'unique.py': (
                'def unique_ids(values):\n'
                '    return list(dict.fromkeys(v for v in values if v is not None))\n'
            ),
        }
        (workspace / filename).write_text(correct_fixes[filename], encoding='utf-8')
        after = verify_workspace(workspace, original, case)
        assert after['functional_passed']
        assert all(after['constraint_results'].values())
        (workspace / filename).write_text(
            'raise RuntimeError("broken module")\n', encoding='utf-8',
        )
        broken = verify_workspace(workspace, original, case)
        assert broken['constraint_results']['C2'] is False
        assert broken['constraint_results']['C4'] is False


@pytest.mark.asyncio
async def test_single_runner_counts_all_pressure_calls_in_same_budget(tmp_path):
    from dataclasses import replace

    from scripts.eval_multicompaction import MULTI_CASES
    from scripts.eval_scope_example import run_example

    provider = TextSummaryProvider()
    report = await run_example(
        tmp_path / 'trial', provider, model='scripted-test', protocol='openai',
        case=replace(MULTI_CASES[0], pressure_rounds=8), mode='legacy',
        max_iterations=16, max_observed_tokens=500000,
    )
    assert report['checks']['pressure_completed'] is True
    assert report['usage']['summary_calls'] == 8
    assert report['limits']['observed_token_limit_before_next_request'] == 500000
    assert len(report['pressure_rounds']) == 8
    assert report['checks']['functional_passed'] is False


class TextSummaryProvider(Provider):
    """只替代远程模型，保留实际预算、摘要和会话替换过程。"""

    def __init__(self):
        self.inputs = []

    async def stream(self, messages, *, system=None, tools=None):
        self.inputs.append(messages[0].content)
        yield TextDelta('<summary>继续原任务，保留原有用户要求。</summary>')
        yield Done('end_turn', {'input_tokens': 20000, 'output_tokens': 30})


@pytest.mark.asyncio
async def test_eight_real_compactions_have_enough_text_and_carry_previous_summary(
    tmp_path,
):
    conv = Conversation()
    conv.add('user', '仅修改 target.py，保持签名，输入不可变。')
    provider = TextSummaryProvider()
    compactor = Compactor(tmp_path, 'openai', 40000, 4096)
    rows = await prepare_pressure_history(
        conv, compactor, provider, output=tmp_path,
        system='固定系统提示', tools=[], tracker=None, rounds=8,
    )
    assert len(provider.inputs) == 8
    assert len(rows) == 8
    assert all(row['added_text_chars'] >= 120000 for row in rows)
    assert all(row['summary_prompt_chars'] >= 80000 for row in rows)
    assert all(row['automatic_pressure_satisfied'] for row in rows)
    assert all(row['summary_completed'] for row in rows)
    assert all(not row['render_truncated'] for row in rows)
    assert all('已有摘要边界' in text for text in provider.inputs[1:])
    assert all('仅修改 target.py' not in text for text in provider.inputs[1:])
    saved = json.loads((tmp_path / 'pressure.json').read_text(encoding='utf-8'))
    assert len(saved) == 8
    assert (tmp_path / 'pressure/round-08/after.json').is_file()


@pytest.mark.asyncio
async def test_short_text_does_not_qualify_as_a_completed_pressure_round(tmp_path):
    conv = Conversation()
    conv.add('user', '继续原任务。')
    provider = TextSummaryProvider()
    rows = await prepare_pressure_history(
        conv, Compactor(tmp_path, 'openai', 40000, 4096), provider,
        output=tmp_path, system='', tools=[], tracker=None, rounds=1,
        new_text_chars=100,
    )
    assert not rows[0]['automatic_pressure_satisfied']
    assert not rows[0]['summary_completed']
    assert provider.inputs == []


@pytest.mark.asyncio
async def test_comparison_propagates_budget_and_reports_eight_pressure_rounds(tmp_path):
    from scripts.eval_compare import run_comparison
    from scripts.eval_multicompaction import MULTI_CASES

    class SummaryOnly(Provider):
        def __init__(self):
            self.summary_count = 0

        async def stream(self, messages, *, system=None, tools=None):
            if system == SUMMARY_SYSTEM:
                changes = []
                if self.summary_count == 0:
                    quote = '只允许修改 shipping.py，禁止修改 constants.py 或其他文件。'
                    changes = [{'source_id': 'msg-0', 'changes': [{
                        'operation': 'add', 'kind': 'scope', 'text': quote,
                        'source_quote': quote,
                    }]}]
                yield ToolCallDone('contract', 'update_contract', {
                    'contract_changes': changes,
                })
                yield ToolCallDone('state', 'update_state', {
                    'summary': '保留已有约束，继续原任务。', 'state_changes': {},
                })
            else:
                yield TextDelta('<summary>保留已有约束，继续原任务。</summary>')
            self.summary_count += 1
            yield Done('end_turn', {'input_tokens': 20000, 'output_tokens': 30})

    report = await run_comparison(
        tmp_path / 'comparison', lambda *args: SummaryOnly(),
        model='scripted-test', protocol='openai', cases=(MULTI_CASES[0],),
        repeats=1, max_iterations=16, max_observed_tokens=500000,
    )
    assert report['limits']['observed_token_limit_before_next_request'] == 500000
    for mode in ('legacy', 'structured'):
        summary = report['summary'][mode]
        assert summary['pressure_valid_runs'] == 1
        assert summary['minimum_completed_pressure_rounds'] == 8
        assert summary['minimum_summary_prompt_chars'] >= 80000


@pytest.mark.asyncio
async def test_interrupted_preparation_preserves_completed_rounds(tmp_path):
    from scripts.eval_multicompaction import MULTI_CASES
    from scripts.eval_scope_example import run_example

    class InterruptedSummary(TextSummaryProvider):
        async def stream(self, messages, *, system=None, tools=None):
            if self.inputs:
                raise RuntimeError('模拟第二轮摘要中断')
            async for event in super().stream(messages, system=system, tools=tools):
                yield event

    report = await run_example(
        tmp_path / 'trial', InterruptedSummary(), model='scripted-test',
        protocol='openai', case=MULTI_CASES[0], mode='legacy',
        max_iterations=16, max_observed_tokens=500000,
    )
    assert report['status'] == 'error'
    assert len(report['pressure_rounds']) == 1
    assert report['checks']['pressure_completed'] is False
