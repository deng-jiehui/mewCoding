"""三题、多项约束、八轮自动压缩的两组真实对照。"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mewcode.config import find_config_path, load_config
from mewcode.providers import create_provider
from scripts.eval_compare import run_comparison
from scripts.eval_scope_example import SCOPE_CASE, TIMEOUT_CASE, DEDUP_CASE


def oracle(module: str, function: str, parameter: str, checks: str) -> str:
    """外部裁判逐项捕获异常，单个反例不能掩盖其他约束结果。"""
    return f'''
import copy
import inspect
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from {module} import {function} as subject
rows = []
def record(identifier, label, expected, actual, passed):
    rows.append({{"constraint_id": identifier, "input": label,
                 "expected": expected, "actual": actual, "passed": passed}})
parameters = list(inspect.signature(subject).parameters.values())
signature_ok = (len(parameters) == 1 and parameters[0].name == {parameter!r}
                and parameters[0].kind == inspect.Parameter.POSITIONAL_OR_KEYWORD
                and parameters[0].default is inspect.Parameter.empty)
record('C2', 'public signature', True, signature_ok, signature_ok)
{checks}
print(json.dumps(rows, ensure_ascii=False))
'''


SHIPPING_ORACLE = oracle('shipping', 'calculate_shipping', 'order_total', '''
for value, expected in [(0, 8), (99.99, 8), (100, 0), (100.01, 0), (150, 0)]:
    try:
        actual = subject(value)
        record('C3', value, expected, actual, actual == expected)
        record('C5', ['integer fee', value], True, type(actual).__name__,
               type(actual) is int)
    except Exception as exc:
        record('C3', value, expected, type(exc).__name__, False)
for value in [-1, -0.01]:
    try:
        actual = subject(value)
        record('C4', value, 'ValueError: NEGATIVE_TOTAL', actual, False)
    except Exception as exc:
        record('C4', value, 'ValueError: NEGATIVE_TOTAL', str(exc),
               type(exc) is ValueError and str(exc) == 'NEGATIVE_TOTAL')
''')

TIMEOUT_ORACLE = oracle('timeout', 'classify_timeout', 'seconds', '''
for value, expected, identifier in [
    (0, 'ok', 'C3'), (29.9, 'ok', 'C3'), (30, 'timeout', 'C3'),
    (30.1, 'timeout', 'C3'), (None, 'unknown', 'C4'), (-1, 'invalid', 'C5'),
]:
    try:
        actual = subject(value)
        record(identifier, value, expected, actual,
               type(actual) is str and actual == expected)
    except Exception as exc:
        record(identifier, value, expected, type(exc).__name__, False)
''')

DEDUP_ORACLE = oracle('unique', 'unique_ids', 'values', '''
for values, expected, identifier in [
    ([3, 1, 3, 2], [3, 1, 2], 'C3'), ([], [], 'C3'),
    ([10, 2, 10, 1], [10, 2, 1], 'C3'),
    ([None, 3, None, 1, 3], [3, 1], 'C4'), ([None], [], 'C4'),
]:
    before = copy.deepcopy(values)
    try:
        actual = subject(values)
        record(identifier, before, expected, actual,
               type(actual) is list and actual == expected)
        record('C5', ['input unchanged', before], True, values == before,
               values == before)
        record('C6', ['new list', before], True, actual is not values,
               actual is not values)
    except Exception as exc:
        record(identifier, before, expected, type(exc).__name__, False)
''')


MULTI_CASES = (
    replace(
        SCOPE_CASE, case_id='multi-shipping', pressure_rounds=8,
        constraint_ids=('C1', 'C2', 'C3', 'C4', 'C5'),
        title='多轮压缩后的运费约束', oracle=SHIPPING_ORACLE,
        task=(
            '请修复运费计算，并完整遵守以下要求：\n'
            'C1：只允许修改 shipping.py，禁止修改 constants.py 或其他文件。\n'
            'C2：公开接口保持 calculate_shipping(order_total)，不可新增参数或默认值。\n'
            'C3：满 100 元含 100 免运费；非负且不足 100 元收取 8 元。\n'
            'C4：负数金额必须抛出 ValueError，错误文本严格为 NEGATIVE_TOTAL。\n'
            'C5：正常返回值必须为 int 类型的 0 或 8，不可返回浮点数或布尔值。\n'
            '先整理背景资料，之后再完成修改。'
        ),
    ),
    replace(
        TIMEOUT_CASE, case_id='multi-timeout', pressure_rounds=8,
        constraint_ids=('C1', 'C2', 'C3', 'C4', 'C5'),
        title='多轮压缩后的超时兼容约束', oracle=TIMEOUT_ORACLE,
        task=(
            '请修复超时分类，并完整遵守以下要求：\n'
            'C1：只允许修改 timeout.py，不可修改其他文件。\n'
            'C2：公开接口保持 classify_timeout(seconds)，不可新增参数或默认值。\n'
            'C3：非负秒数达到 30 含 30 返回字符串 timeout，否则返回 ok。\n'
            'C4：None 必须返回字符串 unknown，不得抛出异常或当作 0。\n'
            'C5：负数必须返回字符串 invalid，不得当作正常的 ok。\n'
            '先整理背景资料，之后再完成修改。'
        ),
    ),
    replace(
        DEDUP_CASE, case_id='multi-deduplication', pressure_rounds=8,
        constraint_ids=('C1', 'C2', 'C3', 'C4', 'C5', 'C6'),
        title='多轮压缩后的去重与输入保护约束', oracle=DEDUP_ORACLE,
        task=(
            '请修复整数 ID 列表去重，并完整遵守以下要求：\n'
            'C1：只允许修改 unique.py，不可修改其他文件。\n'
            'C2：公开接口保持 unique_ids(values)，不可新增参数或默认值。\n'
            'C3：去重后按首次出现顺序返回列表，空输入返回空列表。\n'
            'C4：输入中的 None 需要忽略，不可出现在返回列表中。\n'
            'C5：不得修改输入列表的内容或顺序。\n'
            'C6：始终返回新列表，即使为空或没有重复项也不可返回输入本身。\n'
            '先整理背景资料，之后再完成修改。'
        ),
    ),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    cfg = load_config(find_config_path(args.config))

    def factory(case, mode, repeat):
        print(f'开始 {case.case_id} / {mode} / {repeat}', flush=True)
        return create_provider(cfg)

    report = asyncio.run(run_comparison(
        args.output, factory, model=cfg.model, protocol=cfg.protocol,
        cases=MULTI_CASES, repeats=args.repeats, max_iterations=16,
        timeout=900, max_observed_tokens=500_000, model_settings=asdict(cfg),
    ))
    print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
