"""Measure paired wall time and main-process peak RSS on Linux."""
import argparse
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

if __package__:
    from .check_area import load_build
    from .proof_tools.case_catalog import CASES, source_for
    from .proof_tools.export_postabc import mapping_commands, sha, write_json
else:
    from check_area import load_build
    from proof_tools.case_catalog import CASES, source_for
    from proof_tools.export_postabc import mapping_commands, sha, write_json


def compare(pairs):
    ratios = {k: Fraction(sum(o[k] for b, o in pairs), sum(b[k] for b, o in pairs))
              for k in ('wall_ns', 'main_kib')}
    return dict(percent_change={k: float(100 * (v - 1)) for k, v in ratios.items()},
                ratios={k: str(v) for k, v in ratios.items()})


def parse_log(log, case, variant, reference):
    peaks = re.findall(r'^MAIN_YOSYS_PEAK_KIB=(\d+)$', log, re.M)
    if len(peaks) != 1 or int(peaks[0]) <= 0:
        raise ValueError(f'Invalid RSS measurement for {case}/{variant}')
    if mapping_commands(log, variant == 'optimized') != reference['abc_mapping']:
        raise ValueError(f'ABC9 mapping changed for {case}/{variant}')
    stats = log.rsplit('Printing statistics.', 1)[-1]
    heading = re.search(rf'^=== {re.escape(case)} ===[ \t]*\r?$', stats, re.M)
    if not heading:
        raise ValueError(f'Missing statistics heading for {case}/{variant}')
    block = re.split(r'^=== |Executing CHECK pass', stats[heading.end():], maxsplit=1, flags=re.M)[0]
    # Discard the wire and port totals above the cell breakdown, if present.
    rows = re.split(r'^[ \t]*\d+[ \t]+cells[ \t]*\r?$', block, maxsplit=1, flags=re.M)[-1]
    counts = {}
    for n, name in re.findall(r'^[ \t]*(\d+)[ \t]+(\S+)[ \t]*\r?$', rows, re.M):
        if name in counts:
            raise ValueError(f'Duplicate cell type for {case}/{variant}: {name}')
        counts[name] = int(n)
    if counts != reference['cells']:
        raise ValueError(f'Cell counts changed for {case}/{variant}: {counts}')
    return int(peaks[0])


def sample(out, case, variant, label, exe, ref, env):
    log = out / case / f'{label}-{variant}.log'
    with log.open('xb') as stream:
        start = time.perf_counter_ns()
        subprocess.run([exe, '-Q', '-s', 'synth.ys'], env=env, cwd=log.parent,
                       stdout=stream, stderr=subprocess.STDOUT, check=True)
        wall = time.perf_counter_ns() - start
    peak = parse_log(log.read_text(), case, variant, ref)
    row = dict(case=case, variant=variant, stage=label, wall_ns=wall, main_kib=peak)
    with (out / 'records.jsonl').open('a') as stream:
        stream.write(json.dumps(row) + '\n')
    return row


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('build', type=Path, help='parent of the baseline and optimized installs')
    cli.add_argument('area', type=Path, help='output directory from check_area.py')
    cli.add_argument('out', type=Path, help='new directory for logs and efficiency.json')
    cli.add_argument('--pairs', type=int, default=1, help='measured pairs per case (default: 1)')
    args = cli.parse_args()
    if args.pairs < 1:
        cli.error('--pairs must be positive')
    exes, abc = load_build(args.build)
    refs = {}
    for name, exe in exes.items():
        summary = json.loads((args.area / name / 'summary.json').read_text())
        if sha(exe) != summary['binary'] or abc != summary['abc']:
            raise ValueError(f'{name} binaries changed since area measurement')
        refs[name] = summary['cases']

    out = args.out.resolve()
    out.mkdir(parents=True)
    lib = out / 'main_rss.so'
    subprocess.run(['cc', '-O2', '-shared', '-fPIC', Path(__file__).with_name('main_rss.c'),
                    '-o', lib], check=True)
    env = dict(os.environ, LD_PRELOAD='../main_rss.so', LC_ALL='C')
    for case in CASES:
        folder = out / case
        folder.mkdir()
        rtl = folder / 'input.v'
        shutil.copyfile(source_for(case), rtl)
        if any(sha(rtl) != r[case]['input_sha256'] for r in refs.values()):
            raise ValueError(f'Input changed: {case}')
        (folder / 'synth.ys').write_text(
            f'read_verilog input.v\nsynth_intel -family cycloneiv -top {case}\n')

    for i in range(10):
        sample(out, CASES[0], 'baseline', f'warm{i+1}', exes['baseline'], refs['baseline'][CASES[0]], env)
    rows = {}
    for case in CASES:
        pairs = [[sample(out, case, name, f'run{i+1}', exe, refs[name][case], env)
                  for name, exe in exes.items()] for i in range(args.pairs)]
        rows[case] = compare(pairs)
        print(case, rows[case]['percent_change'], flush=True)
    write_json(out / 'efficiency.json', dict(cases=rows))


if __name__ == '__main__':
    main()
