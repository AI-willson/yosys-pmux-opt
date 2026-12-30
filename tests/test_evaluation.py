"""Check the recorded data and evaluation helpers without invoking synthesis."""
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__' and not __package__:
    sys.path.insert(0, str(ROOT))

from scripts import check_area, measure, prove
from scripts.proof_tools.case_catalog import BENCHMARKS, CASES, source_for
from scripts.proof_tools.export_postabc import sha, validate_cells


def results(name):
    return json.loads((ROOT / 'results' / name).read_text(encoding='utf-8'))


class EvaluationTests(unittest.TestCase):
    def test_benchmarks_and_proof_inputs(self):
        proofs = results('proof_results.json')
        self.assertEqual(len(CASES), 9)
        self.assertEqual(set(CASES), set(proofs))
        self.assertEqual(set(BENCHMARKS.rglob('*.v')), {source_for(c) for c in CASES})
        self.assertEqual(sha(prove.MODEL), prove.MODEL_SHA256)
        for case in CASES:
            with self.subTest(case=case):
                row = proofs[case]
                self.assertEqual((row['status'], row['returncode']), ('PASS', 0))
                self.assertEqual(sha(source_for(case)), row['rtl_sha256'])
                self.assertRegex(source_for(case).read_text(), rf'\bmodule\s+{case}\b')
                # Only the feedback proof specifies an explicit port match list.
                ports = 'clk rst en data_in ctrl_in data_out'.split()
                cfg = prove.eqy_config(case, ports)
                self.assertEqual(hashlib.sha256(cfg.encode()).hexdigest(), row['cfg'])

    def test_area_and_efficiency(self):
        area = results('areas.json')
        cases = area['priority_zero']['cases']
        rows = {v: {c: {'logic': r[v]} for c, r in cases.items()} for v in ('baseline', 'optimized')}
        self.assertEqual(check_area.area_summary(rows), area)
        measured = results('efficiency.json')['cases']
        self.assertEqual(set(measured), set(CASES))
        for case in CASES:
            with self.subTest(case=case):
                ratios = {k: Fraction(v) for k, v in measured[case]['ratios'].items()}
                baseline = {k: v.denominator for k, v in ratios.items()}
                optimized = {k: v.numerator for k, v in ratios.items()}
                self.assertEqual(measure.compare([(baseline, optimized)]), measured[case])

    def test_readme_table(self):
        area = results('areas.json')['priority_zero']
        metrics = results('efficiency.json')['cases']
        proof = results('proof_results.json')
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        rows = [line for line in readme.splitlines() if line.startswith('| ')][2:]
        expected = []
        for case in CASES:
            a = area['cases'][case]
            d = metrics[case]['percent_change']
            expected.append(f"| {case} | {a['baseline']} | {a['optimized']} | {a['percent']:.2f}% | "
                            f"{d['wall_ns']:+.2f}% | {d['main_kib']:+.2f}% | {proof[case]['status']} |")
        self.assertEqual(rows, expected)
        self.assertIn(f"**{area['mean_percent']:.2f}%**", readme)
        for key in ('wall_ns', 'main_kib'):
            peak = max(r['percent_change'][key] for r in metrics.values())
            self.assertIn(f'**{peak:+.2f}%**', readme)

    def test_partial_initialization(self):
        top = {'cells': {'ff': {'type': '$dff', 'connections': {'Q': [2, 3, 4, 5]}}},
               'netnames': {'q': {'bits': [2, 3, 4, 5], 'attributes': {'init': '1x0x'}}}}
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / 'gold.json'
            path.write_text(json.dumps({'modules': {'test': top}}))
            self.assertEqual(prove.init_state(path, 'test'),
                             dict(state_bits=4, zero_added=2, explicit_ones=1))
            initialized = json.loads(path.with_suffix('.init.json').read_text())
            nets = initialized['modules']['test']['netnames']
            self.assertEqual(nets['q']['attributes']['init'], '1x0x')
            self.assertEqual(nets['$pmux_initial_state']['bits'], [2, 4])
            self.assertEqual(nets['$pmux_initial_state']['attributes']['init'], '00')

    def test_flip_flop_pins_must_match_the_model(self):
        pins = dict(clk=[2], d=[3], q=[4], clrn=[5], ena=['1'], asdata=['0'],
                    prn=['1'], aload=['0'], sclr=['0'], sload=['0'])
        cells = {'lut': dict(type='$lut', parameters=dict(WIDTH='1', LUT='01')),
                 'ff': dict(type='dffeas', parameters={}, connections=pins)}
        design = {'modules': {'test': {'cells': cells}}}
        validate_cells(design, 'test')
        for pin in ('clk', 'd', 'q', 'clrn', 'ena', 'prn', 'aload', 'sclr', 'sload'):
            for value in (None, [], [2, 3]):
                with self.subTest(pin=pin, value=value):
                    connections = pins.copy()
                    if value is None:
                        del connections[pin]
                    else:
                        connections[pin] = value
                    cells['ff']['connections'] = connections
                    with self.assertRaisesRegex(RuntimeError, pin):
                        validate_cells(design, 'test')
        for pin, value in (('sload', '1'), ('prn', '0'), ('aload', '1'), ('sclr', '1')):
            with self.subTest(pin=pin):
                cells['ff']['connections'] = {**pins, pin: [value]}
                with self.assertRaisesRegex(RuntimeError, pin):
                    validate_cells(design, 'test')

    def test_measurement_checks_synthesis_and_rss(self):
        log = ('Executing PMUX_OPT pass.\nExecuting ABC9 pass.\nABC: + &ps\nABC: + &if\n'
               'ABC: + &ps -l\nABC: + &verify\nABC: Networks are equivalent.\n'
               '=== test2 ===\n  42 wires\n  16 cells\n  15   cycloneiv_lcell_comb\n'
               '  1   $not\nExecuting CHECK pass.\nMAIN_YOSYS_PEAK_KIB=20480\n')
        ref = dict(abc_mapping=['&if'], cells={'cycloneiv_lcell_comb': 15, '$not': 1})
        self.assertEqual(measure.parse_log(log, 'test2', 'optimized', ref), 20480)
        for bad in (log.replace('15  ', '16  '), log.replace('&if', '&other'),
                    log.replace('=== test2 ===', ''), log.replace('test2', 'other'),
                    log.replace('=== test2 ===', '=== test2 ===\n=== other ==='),
                    log.replace('$not', '$not\n  2   $unexpected'),
                    log.replace('$not', '$not\n  1 unexpected'),
                    log.replace('$not', '$not\n  1   dffeas'),
                    log.replace('$not', '$not\n  1   $not'),
                    log.replace('20480', '0'), log + 'MAIN_YOSYS_PEAK_KIB=20480\n'):
            with self.subTest(log=bad), self.assertRaises(ValueError):
                measure.parse_log(bad, 'test2', 'optimized', ref)


if __name__ == '__main__':
    unittest.main()
