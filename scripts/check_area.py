"""Compare upstream and patched Cyclone IV synthesis and export LUT checkpoints."""
import argparse
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess

if __package__:
    from .proof_tools.case_catalog import CASES, source_for
    from .proof_tools.export_postabc import export_checkpoint, sha, write_json
else:
    from proof_tools.case_catalog import CASES, source_for
    from proof_tools.export_postabc import export_checkpoint, sha, write_json


def load_build(root):
    exes = {name: (root / name / 'bin/yosys').resolve(strict=True)
            for name in ('baseline', 'optimized')}
    abc = {sha(exe.with_name('yosys-abc')) for exe in exes.values()}
    if len(abc) != 1:
        raise ValueError('ABC binaries differ')
    return exes, abc.pop()


def area_summary(rows):
    cases = {}
    total = Fraction(0)
    for case in CASES:
        baseline = rows['baseline'][case]['logic']
        optimized = rows['optimized'][case]['logic']
        reduction = Fraction(baseline - optimized, baseline)
        cases[case] = dict(baseline=baseline, optimized=optimized, percent=float(100 * reduction))
        total += reduction
    mean = total / len(cases)
    return {'priority_zero': dict(cases=cases, mean_percent=float(100 * mean), mean_fraction=str(mean))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path, help='parent of the baseline and optimized installs')
    parser.add_argument('out', type=Path, help='new directory for netlists and areas.json')
    args = parser.parse_args()
    exes, abc = load_build(args.build)
    args.out.mkdir(parents=True)
    rows = {}
    mapping = None
    for name, exe in exes.items():
        version = subprocess.check_output([exe, '-V'], text=True).strip()
        if 'd0e71cfb7' not in version:
            raise ValueError(f'Unexpected Yosys revision: {version}')
        print(name, version, flush=True)
        rows[name] = {}
        for case in CASES:
            dest = args.out / name / case
            dest.mkdir(parents=True)
            shutil.copyfile(source_for(case), dest / 'input.v')
            row = export_checkpoint(exe, dest, case, name == 'optimized')
            if mapping is None:
                mapping = row['abc_mapping']
            if row['abc_mapping'] != mapping:
                raise ValueError(f'ABC9 mapping changed for {name}/{case}')
            if name == 'optimized' and row['input_sha256'] != rows['baseline'][case]['input_sha256']:
                raise ValueError(f'Input changed for {case}')
            rows[name][case] = row
            print(case, row['logic'], flush=True)
        write_json(args.out / name / 'summary.json', dict(binary=sha(exe), abc=abc, cases=rows[name]))
    summary = area_summary(rows)
    write_json(args.out / 'areas.json', summary)
    print(f"Mean reduction: {summary['priority_zero']['mean_percent']:.2f}%")


if __name__ == '__main__':
    main()
