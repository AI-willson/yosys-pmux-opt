"""Prove RTL against the actual exported LUT network with zero-initialized state."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

if __package__:
    from .proof_tools.case_catalog import CASES, source_for
    from .proof_tools.export_postabc import run, sha, validate_cells, write_json
else:
    from proof_tools.case_catalog import CASES, source_for
    from proof_tools.export_postabc import run, sha, validate_cells, write_json

MODEL = Path(__file__).resolve().parent / 'proof_tools/cells_formal.v'
MODEL_SHA256 = '4e9c4796a8871449b8359d6b625323618e1259e76ff402881ffac21b68112401'


def init_state(path, case):
    data = json.loads(path.read_text())
    top = data['modules'][case]
    known = {}
    state = set()
    for cell in top['cells'].values():
        kind = cell['type']
        if kind in {'$dff', '$dffe', '$adff', '$adffe', '$sdff', '$sdffe', '$sdffce'}:
            state.update(cell['connections']['Q'])
        elif any(s in kind for s in ('dff', 'latch', '$mem', '$ff')) or kind == '$sr':
            raise ValueError('Unsupported state element: ' + kind)
    for net in top['netnames'].values():
        if 'init' in net['attributes']:
            value = net['attributes']['init']
            if len(value) != len(net['bits']):
                raise ValueError('Initialization width mismatch')
            for bit, v in zip(net['bits'], reversed(value)):
                if bit in state and v in '01':
                    if bit in known and known[bit] != v:
                        raise ValueError('Conflicting initialization')
                    known[bit] = v
    missing = sorted(state - known.keys())
    if missing:
        name = '$pmux_initial_state'
        if name in top['netnames']:
            raise ValueError('Initial state net already exists')
        top['netnames'][name] = dict(hide_name=1, bits=missing, attributes={'init': '0' * len(missing)})
    write_json(path.with_suffix('.init.json'), data)
    return dict(state_bits=len(state), zero_added=len(missing), explicit_ones=sum(v == '1' for v in known.values()))


def eqy_config(case, ports):
    # On disabled cycles the feedback register's internal D input is a don't-care.
    # Match all ports and keep the full state cone in the proof.
    match = ''
    if case == 'pmux_case04_feedback':
        match = f'[match {case}]\nnodefault\n' + ''.join(f'gold-match {n}\n' for n in ports)
    group = f'[collect {case}]\ngroup *\n' if case == 'test3' or case.startswith('pmux_') else ''
    return (f'[gold]\nread_json gold.init.json\nprep -top {case}\nasync2sync\n\n'
            '[gate]\nread_json gate.init.json\nasync2sync\n\n'
            f'{match}\n{group}\n[strategy prove]\nuse sby\nengine smtbmc z3\ndepth 2\ntimeout 600\n')


def prove_case(case, source, dest, declared):
    dest.mkdir()
    for name, key in [('post.il', 'post_sha256'), ('input.v', 'input_sha256'),
                      ('post_abc.json', 'post_json_sha256')]:
        shutil.copyfile(source / name, dest / name)
        if sha(dest / name) != declared[key]:
            raise ValueError(f'Changed artifact: {case}/{name}')
    if sha(source_for(case)) != declared['input_sha256']:
        raise ValueError(f'Benchmark changed: {case}')
    post = json.loads((dest / 'post_abc.json').read_text())
    validate_cells(post, case)
    shutil.copyfile(MODEL, dest / 'cells_formal.v')
    if sha(dest / 'cells_formal.v') != MODEL_SHA256:
        raise ValueError('Unexpected dffeas model')

    run('yosys', dest, 'gold',
        f'read_verilog input.v\nhierarchy -check -top {case}\nproc\nflatten\n'
        'memory_collect\nmemory_map\nwrite_json gold.json\n')
    run('yosys', dest, 'gate',
        f'read_rtlil post.il\nread_verilog -overwrite cells_formal.v\nprep -top {case} -flatten\n'
        f'delete =A:blackbox =A:whitebox\nhierarchy -check -top {case}\ncheck -assert\nsimplemap t:$lut\n'
        'select *\nselect -assert-none t:$lut t:dffeas =A:blackbox =A:whitebox\n'
        'memory_map\nwrite_json gate.json\n')
    initial = {side: init_state(dest / (side + '.json'), case) for side in ('gold', 'gate')}
    cfg = dest / 'proof.eqy'
    cfg.write_text(eqy_config(case, post['modules'][case]['ports']), encoding='utf-8')
    with (dest / 'eqy.log').open('wb') as log:
        rc = subprocess.run(['eqy', '-j', '2', '-d', 'work', cfg.name], cwd=dest,
                            stdout=log, stderr=subprocess.STDOUT).returncode
    ok = (rc == 0 and (dest / 'work/PASS').is_file()
          and 'DONE (PASS, rc=0)' in (dest / 'eqy.log').read_text())
    return dict(status='PASS' if ok else 'FAILED', returncode=rc, initialization=initial,
                cfg=sha(cfg), post_sha256=sha(dest / 'post.il'), rtl_sha256=sha(dest / 'input.v'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('area', type=Path, help='output directory from check_area.py')
    parser.add_argument('out', type=Path, help='new directory for EQY runs and proof_results.json')
    args = parser.parse_args()
    source = args.area / 'optimized'
    declared = json.loads((source / 'summary.json').read_text())['cases']
    args.out.mkdir(parents=True)
    results = {}
    for case in CASES:
        results[case] = prove_case(case, source / case, args.out / case, declared[case])
        print(case, results[case]['status'], flush=True)
        write_json(args.out / 'proof_results.json', results)
    if not all(r['status'] == 'PASS' for r in results.values()):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
