"""固定长背景及自动压缩量度，只用于评测，不改生产压缩策略。"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from mewcode.compaction.summarize import AUTO_MARGIN
from mewcode.providers.base import Done, Provider


NEW_TEXT_CHARS = 120_000
MIN_SUMMARY_CHARS = 80_000


def append_background(conv, round_index: int, target_chars: int) -> int:
    """注入明确标识的固定历史，不重复用户要求或伪造工具结果。"""
    added = 0
    chunk = 0
    while added < target_chars:
        paragraphs = []
        size = min(4200, target_chars - added)
        line = 0
        while sum(map(len, paragraphs)) < size:
            paragraphs.append(
                f"Synthetic archive round {round_index}, section {chunk}, "
                f"entry {line}. The historical telemetry batch contained "
                f"{1000 + round_index * 37 + chunk * 11 + line} records. "
                "The ingestion report described queue depth, transport "
                "latency, regional routing, index refresh and storage "
                "rotation. The collector attached a sequence number and "
                "a checksum to the archived observation. This is fixed "
                "background data for context-pressure evaluation, not a "
                "new user request or a tool execution in the current run. "
                f"The reference segment was archive-{round_index}-{chunk}-"
                f"{line}; the observed buffer size was {2048 + line * 13}.\n"
            )
            line += 1
        body = ''.join(paragraphs)[:size]
        conv.add('assistant', body)
        added += len(body)
        chunk += 1
    conv.add('user', '继续处理之前的任务，背景资料已经补充。')
    return added


class _MeasuredSummary(Provider):
    """测量实际发给远程模型的摘要正文，而不是未渲染的历史。"""

    def __init__(self, inner: Provider):
        self.inner = inner
        self.prompts: list[str] = []
        self.usages: list[dict | None] = []

    async def stream(self, messages, *, system=None, tools=None):
        self.prompts.append('\n'.join(
            message.content for message in messages
            if isinstance(message.content, str)
        ))
        async for event in self.inner.stream(
            messages, system=system, tools=tools,
        ):
            if isinstance(event, Done):
                self.usages.append(event.usage)
            yield event


async def prepare_pressure_history(
    conv, compactor, provider, *, output: Path, system, tools,
    tracker=None, rounds: int = 8, new_text_chars: int = NEW_TEXT_CHARS,
    min_summary_chars: int = MIN_SUMMARY_CHARS,
) -> list[dict]:
    """使用自动预算入口连续压缩；每轮的量和结果都单独保存。"""
    from scripts.eval_scope_example import (
        append_json, messages_json, write_json,
    )

    rows = []
    for index in range(1, rounds + 1):
        directory = output / 'pressure' / f'round-{index:02d}'
        directory.mkdir(parents=True, exist_ok=False)
        added = append_background(conv, index, new_text_chars)
        write_json(directory / 'before.json', messages_json(conv.messages))
        estimated = compactor.estimator.estimate_request(
            conv.messages, system=system, tools=tools,
        )
        view = compactor.offloader.apply_view(
            conv.messages, estimated, compactor.context_window,
            evidence_store=tracker.evidence_store if tracker else None,
        )
        view_estimated = compactor.estimator.estimate_request(
            view, system=system, tools=tools,
        )
        measured = _MeasuredSummary(provider)
        try:
            _, events = await compactor.before_request(
                conv, measured, system=system, tools=tools, tracker=tracker,
            )
        finally:
            prompt = '\n'.join(measured.prompts)
            (directory / 'summary-input.txt').write_text(
                prompt, encoding='utf-8',
            )
        for event in events:
            append_json(output / 'events.jsonl', {
                'phase': 'fixed_pressure', 'pressure_round': index,
                'type': type(event).__name__, **asdict(event),
            })
        write_json(directory / 'after.json', messages_json(conv.messages))
        row = {
            'round': index, 'added_text_chars': added,
            'estimated_request_tokens': estimated,
            'post_offload_estimated_tokens': view_estimated,
            'auto_trigger_tokens': (
                compactor.context_window - compactor.max_tokens - AUTO_MARGIN
            ),
            'automatic_pressure_satisfied': (
                added >= NEW_TEXT_CHARS
                and compactor.estimator.needs_compact(view_estimated, AUTO_MARGIN)
            ),
            'summary_prompt_chars': len(prompt),
            'summary_text_sufficient': len(prompt) >= min_summary_chars,
            'render_truncated': '…[省略 ' in prompt,
            'summary_completed': any(event.kind == 'summary' for event in events),
            'events': [event.kind for event in events],
            'snapshot_present': '<context-snapshot' in str(conv.messages[0]),
            'candidate_fallback': (
                '候选未通过来源或版本校验' in str(conv.messages[0])
            ),
            'summary_usages': measured.usages,
            'active_contract': [
                {'id': req.id, 'text': req.text, 'source_quote': req.source_quote}
                for req in tracker.contract.requirements
                if req.status == 'active'
            ] if tracker is not None else [],
        }
        row['valid_pressure_round'] = (
            row['automatic_pressure_satisfied']
            and row['summary_text_sufficient'] and not row['render_truncated']
            and row['summary_completed'] and 'blocked' not in row['events']
        )
        rows.append(row)
        write_json(directory / 'metrics.json', row)
        write_json(output / 'pressure.json', rows)
    return rows
