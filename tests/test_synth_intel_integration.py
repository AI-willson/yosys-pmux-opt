"""Check the built-in pass and the Cyclone IV synthesis stages."""
import json
import unittest

if __package__:
    from .test_priority_zero_default import priority_fixture
    from .yosys_test import ROOT, YosysTest
else:
    from test_priority_zero_default import priority_fixture
    from yosys_test import ROOT, YosysTest


TEST2 = ROOT / 'benchmarks/basic/test2.v'
SYNTH = 'synth_intel -family cycloneiv'


class SynthIntelIntegrationTest(YosysTest):
    def module(self, file, top):
        return json.loads((self.work / file).read_text())['modules'][top]

    def check_stage(self, rtl, top):
        log = self.run_yosys(rtl,
            f'{SYNTH} -top {top} -run begin:pmux_opt; write_json before.json; '
            f'{SYNTH} -run pmux_opt:map_bram; write_json after.json', frontend='verilog')
        self.assertEqual(log.count('Executing PMUX_OPT pass'), 1)
        return self.module('before.json', top), self.module('after.json', top), log

    def test_zero_default_chain_becomes_masked_or(self):
        before, after, log = self.check_stage(TEST2.read_text(), 'test2')
        self.assertEqual(sum(c['type'] == '$mux' for c in before['cells'].values()), 4)
        self.assertIn('PMUX_OPT priority_chains=1', log)
        self.assertIn('PMUX_OPT zero_default_chains=1', log)
        output = after['ports']['out']['bits']
        self.assertTrue(any(c['type'] == '$or' and c['connections']['Y'] == output
                            for c in after['cells'].values()))

    def test_default_stage_preserves_rom_table_and_address(self):
        values = [((17 * n * n + 193 * n + 0x2B7) ^ ((n * 0x59) << 2)) & 0xFFF
                  for n in range(32)]
        rtl = ("module rom(input [4:0] addr, output reg [11:0] data);\n"
               "always @* case (addr)\n" +
               "\n".join(f"5'd{n}: data = 12'h{value:03x};" for n, value in enumerate(values)) +
               "\ndefault: data = 0;\nendcase\nendmodule\n")
        before, after, _ = self.check_stage(rtl, 'rom')

        def memories(module):
            return {key: (cell['parameters']['INIT'], cell['connections']['RD_ADDR'])
                    for key, cell in module['cells'].items() if cell['type'] == '$mem_v2'}

        self.assertTrue(memories(before))
        self.assertEqual(memories(after), memories(before))

    def test_init_zero_fills_only_unspecified_register_bits(self):
        rtl = """module state(input clk, input [3:0] d, output reg [3:0] q, output x);
          initial q = 4'b1x0x;
          always @(posedge clk) q <= d;
          assign x = 1'bx;
        endmodule
        """
        self.run_yosys(rtl, 'proc; pmux_opt -init-zero; write_json init.json', frontend='verilog')
        module = self.module('init.json', 'state')
        self.assertEqual(module['netnames']['q']['attributes']['init'], '1000')
        self.assertEqual(module['ports']['x']['bits'], ['x'])

    def test_full_synthesis_preserves_user_script(self):
        log = self.run_yosys(priority_fixture(width=3, name='priority_sample'),
            'scratchpad -set abc9.script "+&sweep; &if -W 300 -v"; '
            f'{SYNTH} -top priority_sample; '
            'scratchpad -assert abc9.script "+&sweep; &if -W 300 -v"')
        self.assertIn('ABC: + &sweep', log)
        self.assertIn('ABC: Networks are equivalent.', log)

    def test_default_mapping_matches_test2_reference(self):
        log = self.run_yosys(TEST2.read_text(),
            f'{SYNTH} -top test2; '
            'scratchpad -assert-unset abc9.script; write_json mapped.json', frontend='verilog')
        self.assertEqual(log.count('Executing PMUX_OPT pass'), 1)
        self.assertIn('PMUX_OPT zero_default_chains=1', log)
        self.assertIn('Executing ABC9 pass', log)
        self.assertIn('ABC: Networks are equivalent.', log)
        cells = self.module('mapped.json', 'test2')['cells']
        count = sum(c['type'] in {'cycloneiv_lcell_comb', '$not'} for c in cells.values())
        self.assertEqual(count, 16)


if __name__ == '__main__':
    unittest.main()
