"""Structural and SAT checks for unsigned arithmetic sharing in PMUX trees."""
import copy
import json
import unittest

if __package__:
    from .yosys_test import YosysTest
else:
    from yosys_test import YosysTest


RTL = '''module top(input [7:0] a,b,c,d,input [3:0] s,output reg [7:0] y);
reg [7:0] x0,x1;
always @* begin
case(s[1:0]) 0:x0=a+b; 1:x0=c-d; default:x0=a^b; endcase
case(s[1:0]) 0:x1=a-d; 1:x1=c+b; default:x1=c^d; endcase
case(s[3:2]) 0:y=x0; 1:y=x1; 2:y=a; default:y=d; endcase
end
endmodule
'''


def module(design):
    return design['modules']['top']


def alus(design):
    return [cell for cell in module(design)['cells'].values() if cell['type'] == '$alu']


def root_name(design):
    top = module(design)
    return next(name for name, cell in top['cells'].items()
                if cell['type'] == '$pmux' and cell['connections']['Y'] == top['ports']['y']['bits'])


def mux(kind, a, b, s, y):
    params = {'WIDTH': f'{len(y):032b}'}
    if kind == '$pmux':
        params['S_WIDTH'] = f'{len(s):032b}'
    return dict(hide_name=0, type=kind, attributes={}, parameters=params,
                port_directions=dict(A='input', B='input', S='input', Y='output'),
                connections=dict(A=a, B=b, S=s, Y=y))


def make_many(base, count, shared):
    """Build independent PMUX roots with either common or disjoint ALUs."""
    design = copy.deepcopy(base)
    top = module(design)
    templates = alus(design)
    top['cells'] = {}
    top['netnames'] = {}
    outputs = []
    for i in range(1 if shared else count):
        for k, template in enumerate(templates):
            cell = copy.deepcopy(template)
            for port, offset in [('Y', 0), ('X', 8), ('CO', 16)]:
                start = 10000 + i * 128 + k * 24 + offset
                cell['connections'][port] = list(range(start, start + 8))
            top['cells'][f'alu_{i}_{k}'] = cell
    for i in range(count):
        y = list(range(100000 + i * 8, 100008 + i * 8))
        outputs.extend(y)
        branches = [bit for k in range(4)
                    for bit in top['cells'][f'alu_{0 if shared else i}_{k}']['connections']['Y']]
        top['cells'][f'root_{i}'] = mux('$pmux', ['0'] * 8, branches, top['ports']['s']['bits'], y)
    top['ports']['y']['bits'] = outputs
    return design


class ArithmeticTests(YosysTest):
    def prepare(self, rtl=RTL):
        self.run_yosys(rtl, 'proc; opt; alumacc; opt_clean; write_json coarse.json', frontend='verilog')
        design = json.loads((self.work / 'coarse.json').read_text())
        self.assertEqual(len(alus(design)), 4)
        return design

    def stage(self, design, *, inspect=False, partial=False):
        (self.work / 'input.json').write_text(json.dumps(design))
        selection = 'select top/t:$pmux; ' if partial else ''
        option = ' -inspect' if inspect else ''
        log = self.yosys('read_json input.json; write_json before.json; '
                         f'{selection}pmux_opt -preserve-priority{option}; select *; write_json after.json')
        before = json.loads((self.work / 'before.json').read_text())
        after = json.loads((self.work / 'after.json').read_text())
        return before, after, log

    def prove(self, gold, gate, *, undef=False, fault=False):
        (self.work / 'gold.json').write_text(json.dumps(gold))
        (self.work / 'gate.json').write_text(json.dumps(gate))
        flag = ' -ignore_gold_x' if undef else ''
        sat = '-enable_undef' if undef else '-set-def-inputs'
        verify = '' if fault else ' -verify'
        log = self.yosys('read_json gold.json; rename top gold; read_json gate.json; rename top gate; '
                         f'miter -equiv -flatten{flag} gold gate miter; hierarchy -top miter; '
                         f'techmap; opt; sat {sat} -prove trigger 0{verify} -show-inputs -show-outputs',
                         timeout=90)
        self.assertIn('FAIL!' if fault else 'SUCCESS!', log)

    def test_sharing_preserves_root_and_is_idempotent(self):
        base = self.prepare()
        name = root_name(base)
        module(base)['cells'][name]['attributes']['user_annotation'] = 'preserved'
        before, after, log = self.stage(base)
        self.assertEqual(len(alus(after)), 1)
        self.assertIn('arithmetic_trees=1', log)
        old = module(before)['cells'][name]
        new = module(after)['cells'][name]
        self.assertEqual(new['attributes'], old['attributes'])
        self.assertEqual(new['connections']['Y'], old['connections']['Y'])
        self.prove(before, after)
        self.prove(before, after, undef=True)
        _, twice, log = self.stage(after)
        self.assertEqual(len(alus(twice)), 1)
        self.assertIn('arithmetic_trees=0', log)
        self.prove(after, twice, undef=True)

    def test_subtract_carry_fault_is_detected(self):
        before, after, _ = self.stage(self.prepare())
        self.assertEqual(len(alus(after)), 1)
        alus(after)[0]['connections']['CI'] = ['0']
        self.prove(before, after, fault=True)

    def test_inspection_leaves_design_intact(self):
        before, after, log = self.stage(self.prepare(), inspect=True)
        self.assertIn('arithmetic_trees=1', log)
        self.assertEqual(before['modules'], after['modules'])

    def test_ineligible_trees(self):
        base = self.prepare()
        for kind in ('signed', 'carry', 'side_output', 'carry_output', 'outside_users',
                     'keep_root', 'keep_child', 'keep_module', 'keep_wire', 'partial',
                     'small_width', 'leaf_bound', 'extension', 'bi_mismatch',
                     'selector_dependency', 'tree_selector_dependency'):
            with self.subTest(kind=kind):
                design = copy.deepcopy(base)
                top = module(design)
                units = alus(design)
                root = top['cells'][root_name(design)]
                child = next(c for c in top['cells'].values() if c['type'] == '$pmux' and c is not root)
                if kind == 'signed':
                    for cell in units:
                        cell['parameters']['A_SIGNED'] = cell['parameters']['B_SIGNED'] = f'{1:032b}'
                elif kind == 'carry':
                    for cell in units:
                        cell['connections']['CI'] = top['ports']['s']['bits'][:1]
                elif kind in ('side_output', 'carry_output', 'outside_users'):
                    port = {'side_output': 'X', 'carry_output': 'CO', 'outside_users': 'Y'}[kind]
                    bits = [b for cell in units for b in cell['connections'][port]]
                    top['ports']['extra'] = dict(direction='output', bits=bits)
                elif kind.startswith('keep_'):
                    target = {'keep_module': top, 'keep_wire': top['netnames']['y'],
                              'keep_root': root, 'keep_child': child}[kind]
                    target['attributes']['keep'] = '1'
                elif kind == 'extension':
                    for cell in units:
                        cell['parameters']['A_WIDTH'] = f'{7:032b}'
                        cell['connections']['A'] = cell['connections']['A'][:7]
                elif kind == 'bi_mismatch':
                    for cell in units:
                        cell['connections']['BI'] = ['1' if cell['connections']['CI'] == ['0'] else '0']
                elif kind in ('selector_dependency', 'tree_selector_dependency'):
                    cell = units[0] if kind == 'selector_dependency' else child
                    root['connections']['S'] = cell['connections']['Y'][:len(root['connections']['S'])]
                elif kind == 'small_width':
                    design = self.prepare(RTL.replace('[7:0]', '[3:0]'))
                elif kind == 'leaf_bound':
                    root['parameters']['S_WIDTH'] = f'{64:032b}'
                    root['connections']['S'] = [top['ports']['s']['bits'][0]] * 64
                    root['connections']['B'] = [b for cell in units * 16 for b in cell['connections']['Y']]
                before, after, log = self.stage(design, partial=kind == 'partial')
                self.assertIn('arithmetic_trees=0', log)
                self.assertEqual(len(alus(after)), len(alus(before)))

    def test_internal_unknown_selector_preserves_known_result(self):
        # Each adder produces 0x55, even when the binary mux selector is unknown.
        design = self.prepare()
        top = module(design)
        units = alus(design)
        top['cells'] = {n: c for n, c in top['cells'].items() if c['type'] == '$alu'}
        for i, cell in enumerate(units):
            pins = cell['connections']
            pins['A'] = list(f'{i + 1:08b}'[::-1])
            pins['B'] = list(f'{84 - i:08b}'[::-1])
            pins['CI'] = pins['BI'] = ['0']
        y0, y1, y2, y3 = [c['connections']['Y'] for c in units]
        mid = list(range(5000, 5008))
        top['cells']['x_mux'] = mux('$mux', y0, y1, ['x'], mid)
        top['cells']['root'] = mux('$pmux', ['0'] * 8, mid + y2 + y3,
                                   top['ports']['s']['bits'][:3], top['ports']['y']['bits'])
        _, after, log = self.stage(design)
        self.assertIn('arithmetic_trees=0', log)
        self.prove(design, after, undef=True)
        self.yosys('read_json after.json; techmap; opt; '
                   'sat -enable_undef -set-def-inputs -set s 1 -prove y 85 -verify')

    def test_index_reuse_and_rewrite_limit(self):
        base = self.prepare()
        for count, shared, changes, builds in [(400, True, 0, 1), (40, False, 32, 32)]:
            with self.subTest(roots=count):
                _, _, log = self.stage(make_many(base, count, shared))
                self.assertIn(f'arithmetic_trees={changes} arithmetic_index_builds={builds}', log)

    def test_other_widths_and_operands(self):
        for width in (9, 16, 24):
            with self.subTest(width=width):
                rtl = RTL.replace('[7:0]', f'[{width-1}:0]').replace('x0=a+b', 'x0=d+b').replace('x1=c+b', 'x1=c+a')
                before, after, _ = self.stage(self.prepare(rtl))
                self.assertEqual(len(alus(after)), 1)
                self.prove(before, after)


if __name__ == '__main__':
    unittest.main()
