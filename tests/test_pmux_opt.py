"""Check built-in PMUX transformations on small RTLIL and Verilog designs."""
import json
import unittest

if __package__:
    from .yosys_test import YosysTest
else:
    from yosys_test import YosysTest


def fixture(name, a_bits, b_bits, lanes, keep=False, aliases=False):
    """Make a small RTLIL circuit from hand-specified LSB-first input bits."""
    width = len(a_bits)
    def signal(bits):
        return '{ ' + ' '.join(bits[::-1]) + ' }'
    return f'''module \\{name}
  wire width 16 input 1 \\d
  wire width {lanes} input 2 \\s
  wire width {width} output 3 \\y
''' + ('  wire width 16 \\alias\n  connect \\alias \\d\n' if aliases else '') + (
        '  attribute \\keep 1\n' if keep else '') + f'''  cell $pmux \\mux
    parameter \\WIDTH {width}
    parameter \\S_WIDTH {lanes}
    connect \\A {signal(a_bits)}
    connect \\B {signal(b_bits)}
    connect \\S \\s
    connect \\Y \\y
  end
end
'''


def bit(i, alias=False):
    return f'\\{"alias" if alias else "d"} [{i}]'


DUP = fixture('duplicate', [bit(0), bit(0), bit(1), bit(1)],
              [bit(2), bit(2), bit(3), bit(3), bit(4), bit(4), bit(5), bit(5)], 2)
UNIQUE = fixture('unique', [bit(0), bit(0), bit(1)],
                 [bit(2), bit(3), bit(2), bit(4), bit(4), bit(4)], 2)
LATE_DIFFERENCE = fixture('late_difference', [bit(0), bit(0)],
                          [bit(1), bit(1), bit(2), bit(3)], 2)
ALIAS = fixture('aliased', [bit(0), bit(0, True)],
                [bit(1), bit(1, True), bit(2), bit(2, True)], 2, aliases=True)
KEPT = DUP.replace('\\duplicate', '\\kept').replace('  cell $pmux', '  attribute \\keep 1\n  cell $pmux')
INTERLEAVED = fixture('interleaved', [bit(0), bit(1), bit(0), "1'0", bit(1)],
    [bit(2), bit(3), bit(2), "1'x", bit(3),
     bit(4), bit(5), bit(4), "1'1", bit(5),
     bit(6), bit(7), bit(6), "1'0", bit(7)], 3)

PRIORITY = r'''module \priority
  wire width 5 input 1 \base
  wire width 5 input 2 \d0
  wire width 5 input 3 \d1
  wire width 5 input 4 \d2
  wire width 5 input 5 \d3
  wire width 4 input 6 \s
  wire width 5 output 7 \y
  wire width 5 \w1
  wire width 5 \w2
  wire width 5 \w3
  cell $mux \c3
    parameter \WIDTH 5
    connect \A \base
    connect \B \d3
    connect \S \s [3]
    connect \Y \w3
  end
  cell $mux \c2
    parameter \WIDTH 5
    connect \A \w3
    connect \B \d2
    connect \S \s [2]
    connect \Y \w2
  end
  cell $mux \c1
    parameter \WIDTH 5
    connect \A \w2
    connect \B \d1
    connect \S \s [1]
    connect \Y \w1
  end
  cell $mux \c0
    parameter \WIDTH 5
    connect \A \w1
    connect \B \d0
    connect \S \s [0]
    connect \Y \y
  end
end
'''

CONDITIONAL = r'''module \conditional
  wire width 3 input 1 \d
  wire width 3 input 2 \base
  wire width 3 output 3 \y
  wire \match
  cell $eq \condition
    parameter \A_SIGNED 0
    parameter \B_SIGNED 0
    parameter \A_WIDTH 3
    parameter \B_WIDTH 3
    parameter \Y_WIDTH 1
    connect \A \d
    connect \B 3'101
    connect \Y \match
  end
  cell $pmux \selector
    parameter \WIDTH 3
    parameter \S_WIDTH 1
    connect \A \base
    connect \B \d
    connect \S \match
    connect \Y \y
  end
end
'''

SWAPPED_PAIRS = r'''module \swapped_pairs
  wire width 4 input 1 \x0
  wire width 4 input 2 \y0
  wire width 4 input 3 \x1
  wire width 4 input 4 \y1
  wire width 5 input 5 \s
  wire width 4 output 6 \p
  wire width 4 output 7 \q
  cell $pmux \p_sel
    parameter \WIDTH 4
    parameter \S_WIDTH 5
    connect \A 4'0000
    connect \B { \x0 \y1 \x1 \y0 \x0 }
    connect \S \s
    connect \Y \p
  end
  cell $pmux \q_sel
    parameter \WIDTH 4
    parameter \S_WIDTH 5
    connect \A 4'0000
    connect \B { \y0 \x1 \y1 \x0 \y0 }
    connect \S \s
    connect \Y \q
  end
end
'''

SWAPPED_PAIRS_WITH_KEEP = SWAPPED_PAIRS.rsplit('end\n', 1)[0] + r'''  wire width 4 \k
  attribute \keep 1
  cell $pmux \protected
    parameter \WIDTH 4
    parameter \S_WIDTH 5
    connect \A 4'0000
    connect \B 20'00000000000000000000
    connect \S \s
    connect \Y \k
  end
end
'''

SMALL_ROM = '''module small_rom(input [2:0] addr, output [1:0] out);
  reg [1:0] rom_data [0:7];
  initial begin
    rom_data[0]=0; rom_data[1]=1; rom_data[2]=2; rom_data[3]=3;
    rom_data[4]=3; rom_data[5]=1; rom_data[6]=0; rom_data[7]=2;
  end
  assign out = rom_data[addr];
endmodule
'''


class PmuxOptTests(YosysTest):
    def transform(self, text, command='pmux_opt'):
        self.run_yosys(text, command + '; check -assert; select *; write_json out.json')
        return json.loads((self.work/'out.json').read_text())['modules']

    def width(self, mod):
        return int(mod['cells']['mux']['parameters']['WIDTH'], 2)

    def test_duplicate_columns_are_computed_once(self):
        mod = self.transform(DUP)['duplicate']
        self.assertEqual(self.width(mod), 2)
        y = mod['ports']['y']['bits']
        self.assertEqual(y[0], y[1])
        self.assertEqual(y[2], y[3])
        self.assertNotEqual(y[0], y[2])

    def test_distinct_default_or_branch_bits_must_not_merge(self):
        self.assertEqual(self.width(self.transform(UNIQUE)['unique']), 3)

    def test_difference_only_in_last_branch_prevents_merging(self):
        self.assertEqual(self.width(self.transform(LATE_DIFFERENCE)['late_difference']), 2)

    def test_aliases_are_canonicalized(self):
        self.assertEqual(self.width(self.transform(ALIAS)['aliased']), 1)

    def test_keep_attribute_is_respected(self):
        self.assertEqual(self.width(self.transform(KEPT)['kept']), 4)

    def test_selection_does_not_modify_other_modules(self):
        mods = self.transform(DUP + DUP.replace('\\duplicate', '\\other'), 'pmux_opt duplicate')
        self.assertEqual(self.width(mods['duplicate']), 2)
        self.assertEqual(self.width(mods['other']), 4)

    def test_second_run_is_idempotent(self):
        mods = self.transform(DUP, 'pmux_opt; pmux_opt')
        self.assertEqual(self.width(mods['duplicate']), 2)

    def test_inspection_does_not_change_circuit(self):
        self.assertEqual(self.width(self.transform(DUP, 'pmux_opt -inspect')['duplicate']), 4)

    def test_interleaved_columns_preserve_all_branch_functions(self):
        self.assertEqual(self.width(self.transform(INTERLEAVED)['interleaved']), 3)
        # All input combinations, including undefined PMUX selector combinations;
        # -undef models undefined gold behavior. No one-hot input assumption.
        self.run_yosys(INTERLEAVED, 'hierarchy -top interleaved; design -save original; '
            'pmux_opt; rename interleaved gate; design -stash optimized; '
            'design -copy-from original -as gold interleaved; '
            'design -copy-from optimized -as gate gate; equiv_make gold gate equiv; '
            'hierarchy -top equiv; equiv_simple -undef; equiv_status -assert')

    def test_priority_mux_chain_becomes_one_hot_pmux_and_remains_equivalent(self):
        mod = self.transform(PRIORITY)['priority']
        self.assertEqual(mod['cells']['c0']['type'], '$pmux')
        self.assertEqual(int(mod['cells']['c0']['parameters']['S_WIDTH'], 2), 4)
        self.run_yosys(PRIORITY, 'hierarchy -top priority; design -save original; '
            'pmux_opt; rename priority gate; design -stash optimized; '
            'design -copy-from original -as gold priority; '
            'design -copy-from optimized -as gate gate; '
            'miter -equiv -flatten gold gate miter; hierarchy -top miter; '
            'techmap; opt; sat -verify -prove trigger 0')

    def test_inspection_does_not_change_priority_chain(self):
        mod = self.transform(PRIORITY, 'pmux_opt -inspect')['priority']
        self.assertEqual(mod['cells']['c0']['type'], '$mux')

    def test_comparator_constrains_selected_pmux_branch(self):
        mod = self.transform(CONDITIONAL)['conditional']
        self.assertEqual(mod['cells']['selector']['connections']['B'], ['1', '0', '1'])
        self.run_yosys(CONDITIONAL, 'hierarchy -top conditional; design -save original; '
            'pmux_opt; rename conditional gate; design -stash optimized; '
            'design -copy-from original -as gold conditional; '
            'design -copy-from optimized -as gate gate; '
            'miter -equiv -flatten gold gate miter; hierarchy -top miter; '
            'techmap; opt; sat -verify -prove trigger 0')

    def test_two_pmuxes_share_swapped_branch_pairs(self):
        mod = self.transform(SWAPPED_PAIRS)['swapped_pairs']
        self.assertFalse(any(c['type'] == '$pmux' for c in mod['cells'].values()))
        self.run_yosys(SWAPPED_PAIRS, 'hierarchy -top swapped_pairs; design -save original; '
            'pmux_opt; rename swapped_pairs gate; design -stash optimized; '
            'design -copy-from original -as gold swapped_pairs; '
            'design -copy-from optimized -as gate gate; '
            'miter -equiv -ignore_gold_x -flatten gold gate miter; hierarchy -top miter; '
            'techmap; opt; sat -verify -prove trigger 0')

    def test_tree_mapping_preserves_unrelated_keep_pmux(self):
        mod = self.transform(SWAPPED_PAIRS_WITH_KEEP)['swapped_pairs']
        self.assertEqual(mod['cells']['protected']['type'], '$pmux')
        self.assertEqual(mod['cells']['protected']['attributes']['keep'], '00000000000000000000000000000001')
        self.assertEqual(sum(c['type'] == '$pmux' for c in mod['cells'].values()), 1)

    def test_constant_rom_address_reordering_preserves_lookup(self):
        self.run_yosys(SMALL_ROM,
            'proc; memory_collect; write_json original_rom.json', frontend='verilog')
        self.run_yosys(SMALL_ROM,
            'proc; memory_collect; pmux_opt -rom-order 201; check -assert; '
            'write_json rom.json', frontend='verilog')
        original = json.loads((self.work/'original_rom.json').read_text())['modules']['small_rom']
        mod = json.loads((self.work/'rom.json').read_text())['modules']['small_rom']
        before = [c for c in original['cells'].values() if c['type'] == '$mem_v2']
        after = [c for c in mod['cells'].values() if c['type'] == '$mem_v2']
        self.assertEqual(len(before), 1)
        self.assertEqual(len(after), 1)
        self.assertNotEqual(before[0]['connections']['RD_ADDR'], after[0]['connections']['RD_ADDR'])
        self.assertNotEqual(before[0]['parameters']['INIT'], after[0]['parameters']['INIT'])
        self.run_yosys(SMALL_ROM,
            'proc; memory_collect; hierarchy -top small_rom; design -save original; '
            'pmux_opt -rom-order 201; rename small_rom gate; design -stash optimized; '
            'design -copy-from original -as gold small_rom; '
            'design -copy-from optimized -as gate gate; memory_map; '
            'miter -equiv -flatten gold gate miter; hierarchy -top miter; '
            'techmap; opt; sat -verify -prove trigger 0', frontend='verilog')


if __name__ == '__main__':
    unittest.main(verbosity=2)
