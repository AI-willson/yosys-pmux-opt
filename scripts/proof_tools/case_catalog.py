"""Benchmark top modules and their default-parameter RTL sources."""
from pathlib import Path

BENCHMARKS = Path(__file__).resolve().parents[2] / 'benchmarks'
BASIC = ('test1', 'test2', 'test3', 'test4')
CASES = BASIC + (
    'pmux_case01_balanced',
    'pmux_case02_pipeline',
    'pmux_case03_crossbar',
    'pmux_case04_feedback',
    'pmux_case05_nested',
)


def source_for(case):
    if case not in CASES:
        raise ValueError(f'Unknown benchmark: {case}')
    folder = 'basic' if case in BASIC else 'pmux_cases'
    return BENCHMARKS / folder / f'{case}.v'
