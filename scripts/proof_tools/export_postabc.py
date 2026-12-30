"""Export and validate the Cyclone IV netlist just before map_cells."""
from collections import Counter
import hashlib
import json
import re
import subprocess


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def run(exe, directory, name, script):
    (directory / (name + '.ys')).write_text(script, encoding='utf-8')
    with (directory / (name + '.log')).open('wb') as log:
        subprocess.run([exe, '-Q', '-s', name + '.ys'], cwd=directory,
                       stdout=log, stderr=subprocess.STDOUT, check=True)


def mapping_commands(log, optimized):
    """Check the optimizer and ABC9 execution and extract the mapping steps."""
    if (log.count('Executing PMUX_OPT pass') != int(optimized)
            or 'Executing ABC9 pass' not in log
            or log.count('ABC: Networks are equivalent.') != 1):
        raise ValueError('Unexpected PMUX or ABC9 execution')
    commands = [' '.join(s.split()) for s in re.findall(r'^ABC: \+ (.+)$', log, re.M)]
    start = commands.index('&ps') + 1
    stop = commands.index('&ps -l', start)
    if start == stop or commands.count('&verify') != 1:
        raise ValueError('Missing ABC mapping or verification command')
    return commands[start:stop]


def validate_cells(data, case):
    cells = data['modules'][case]['cells']
    counts = dict(sorted(Counter(c['type'] for c in cells.values()).items()))
    if counts.get('$lut', 0) <= 0 or counts.get('cycloneiv_lcell_comb', 0):
        raise RuntimeError(f'Incorrect LUT-stage object: {counts}')
    unsupported = set(counts) - {'$lut', '$not', 'dffeas'}
    if unsupported:
        raise RuntimeError(f'Unmodeled cells: {sorted(unsupported)}')
    for name, cell in cells.items():
        if cell['type'] == '$lut':
            width = int(cell['parameters']['WIDTH'], 2)
            lut = cell['parameters']['LUT']
            if set(lut) - {'0', '1'} or len(lut) != 2 ** width:
                raise RuntimeError(f'Undefined/malformed LUT: {name}')
        elif cell['type'] == 'dffeas':
            pins = cell['connections']
            # asdata is unused when both load controls are tied low.
            for pin in ('clk', 'd', 'q', 'clrn', 'ena'):
                bits = pins.get(pin)
                if not isinstance(bits, list) or len(bits) != 1:
                    raise RuntimeError(f'Missing or malformed FF pin: {name} {pin}')
            for pin, expected in [('prn', '1'), ('aload', '0'), ('sclr', '0'), ('sload', '0')]:
                if pins.get(pin) != [expected]:
                    raise RuntimeError(f'Unsupported FF {name} {pin}')
            params = cell['parameters']
            if set(params) - {'power_up', 'is_wysiwyg'}:
                raise RuntimeError(f'Unknown FF parameter: {name}: {params}')
            if params.get('power_up', 'dontcare') not in {'dontcare', 'low', 'high'}:
                raise RuntimeError(f'Unknown FF initial value: {name}: {params}')
            if params.get('is_wysiwyg', 'false') not in {'false', 'TRUE'}:
                raise RuntimeError(f'Unknown FF mode: {name}: {params}')
    return counts


def export_checkpoint(exe, directory, case, optimized):
    """Check that continuing from the LUT stage gives the full synthesis output."""
    synth = f'synth_intel -family cycloneiv -top {case}'
    run(exe, directory, 'full',
        f'read_verilog input.v\n{synth}\nwrite_verilog -noattr full.v\nwrite_json full.json\n')
    run(exe, directory, 'checkpoint',
        f'read_verilog input.v\n{synth} -run begin:map_cells\nwrite_rtlil post.il\n'
        f'{synth} -run map_cells:\nwrite_verilog -noattr resumed.v\n'
        'design -reset\nread_rtlil post.il\nwrite_json post_abc.json\n')
    if sha(directory / 'full.v') != sha(directory / 'resumed.v'):
        raise ValueError(f'Resumed netlist differs for {case}')
    post = directory / 'post_abc.json'
    validate_cells(json.loads(post.read_text()), case)
    mapping = mapping_commands((directory / 'full.log').read_text(), optimized)
    if mapping_commands((directory / 'checkpoint.log').read_text(), optimized) != mapping:
        raise ValueError(f'Checkpoint mapping differs for {case}')
    cells = json.loads((directory / 'full.json').read_text())['modules'][case]['cells']
    counts = Counter(cell['type'] for cell in cells.values())
    if set(counts) - {'cycloneiv_lcell_comb', '$not', 'dffeas'}:
        raise ValueError(f'Unexpected mapped cells for {case}: {counts}')
    return dict(logic=counts['cycloneiv_lcell_comb'] + counts['$not'], cells=counts,
                input_sha256=sha(directory / 'input.v'), post_sha256=sha(directory / 'post.il'),
                post_json_sha256=sha(post), abc_mapping=mapping)
