"""Check swapped PMUX lane sharing, selection and keep attributes."""
import json
import unittest

if __package__:
    from .test_pmux_opt import SWAPPED_PAIRS
    from .yosys_test import YosysTest
else:
    from test_pmux_opt import SWAPPED_PAIRS
    from yosys_test import YosysTest


def paired_fixture():
    # Only p and q may share both swapped pairs. The protected cell has
    # the same lanes as q. RTLIL concatenations put the high lane first.
    lines = [
        "module \\pair_index",
        "  wire width 4 input 1 \\default",
        "  wire width 4 input 2 \\alternate",
        "  wire width 4 input 3 \\x0",
        "  wire width 4 input 4 \\y0",
        "  wire width 4 input 5 \\x1",
        "  wire width 4 input 6 \\y1",
        "  wire width 4 input 7 \\u0",
        "  wire width 4 input 8 \\u1",
        "  wire width 4 input 9 \\u2",
        "  wire width 4 input 10 \\u3",
        "  wire width 4 input 11 \\s",
    ]
    specs = [
        ("protected", "default", ("y0", "x0", "y1", "x1"), True),
        ("p", "default", ("x0", "y0", "x1", "y1"), False),
        ("unrelated", "default", ("u0", "u1", "u2", "u3"), False),
        ("other_default", "alternate", ("y0", "x0", "y1", "x1"), False),
        ("q", "default", ("y0", "x0", "y1", "x1"), False),
    ]
    for index, (name, default, lanes, keep) in enumerate(specs, 12):
        lines.append(f"  wire width 4 output {index} \\{name}_out")
        if keep:
            lines.append("  attribute \\keep 1")
        lines.extend((
            f"  cell $pmux \\{name}",
            "    parameter \\WIDTH 4",
            "    parameter \\S_WIDTH 4",
            f"    connect \\A \\{default}",
            "    connect \\B { " + " ".join("\\" + lane for lane in reversed(lanes)) + " }",
            "    connect \\S \\s",
            f"    connect \\Y \\{name}_out",
            "  end",
        ))
    lines.append("end")
    return "\n".join(lines) + "\n"


class PairIndexTests(YosysTest):
    def check_dependent_pair(self, source):
        log = self.run_yosys(source,
            "hierarchy -top swapped_pairs; check -assert; design -save original; "
            "pmux_opt swapped_pairs/p_sel swapped_pairs/q_sel; check -assert; "
            "rename swapped_pairs gate; design -stash optimized; "
            "design -copy-from original -as gold swapped_pairs; "
            "design -copy-from optimized -as gate gate; "
            "miter -equiv -ignore_gold_x -flatten gold gate miter; hierarchy -top miter; "
            "sat -enable_undef -set-def-inputs -verify -prove trigger 0")
        self.assertIn("PMUX_OPT swapped_lane_pairs=0", log)
        self.assertIn("SUCCESS!", log)

    def test_direct_dependency_in_unpaired_lane(self):
        source = SWAPPED_PAIRS.replace(r"connect \B { \y0 \x1 \y1 \x0 \y0 }",
                                       r"connect \B { \p \x1 \y1 \x0 \y0 }")
        self.check_dependent_pair(source)

    def test_reverse_dependency_through_unselected_logic(self):
        # Only one bit of q feeds p, via an alias and a cell outside the selection.
        source = SWAPPED_PAIRS.replace(r"connect \B { \x0 \y1", r"connect \B { \via \y1")
        self.check_dependent_pair(source.replace(r"  cell $pmux \p_sel", r'''  wire \alias
  wire width 4 \via
  connect \alias \q [3]
  cell $not \invert
    parameter \A_SIGNED 0
    parameter \A_WIDTH 4
    parameter \Y_WIDTH 4
    connect \A { \alias \x0 [2:0] }
    connect \Y \via
  end
  cell $pmux \p_sel'''))

    def test_register_breaks_dependency(self):
        source = SWAPPED_PAIRS.replace(r"connect \B { \y0 \x1", r"connect \B { \prev \x1")
        source = source.replace(r"  cell $pmux \q_sel", r'''  wire input 8 \clk
  wire width 4 \prev
  cell $dff \reg
    parameter \WIDTH 4
    parameter \CLK_POLARITY 1
    connect \CLK \clk
    connect \D \p
    connect \Q \prev
  end
  cell $pmux \q_sel''')
        log = self.run_yosys(source, "pmux_opt; check -assert")
        self.assertIn("PMUX_OPT swapped_lane_pairs=2", log)

    def test_transparent_latch_preserves_dependency(self):
        source = SWAPPED_PAIRS.replace(r"connect \B { \y0 \x1", r"connect \B { \prev \x1")
        source = source.replace(r"  cell $pmux \q_sel", r'''  wire input 8 \en
  wire width 4 \prev
  cell $dlatch \lat
    parameter \WIDTH 4
    parameter \EN_POLARITY 1
    connect \EN \en
    connect \D \p
    connect \Q \prev
  end
  cell $pmux \q_sel''')
        self.check_dependent_pair(source)

    def test_pairing_updates_reachability_for_later_pairs(self):
        # Initially p drives r and t drives q. Sharing either (p, q) or
        # (r, t) is safe, but sharing both would close a loop.
        source = SWAPPED_PAIRS.replace(r"connect \B { \y0 \x1", r"connect \B { \t \x1")
        source = source.replace(r"  cell $pmux \p_sel", r'''  wire width 5 input 8 \s2
  wire width 4 output 9 \r
  wire width 4 output 10 \t
  cell $pmux \p_sel''')
        source = source.rsplit("end\n", 1)[0] + r'''  cell $pmux \r_sel
    parameter \WIDTH 4
    parameter \S_WIDTH 5
    connect \A 4'0000
    connect \B { \p \y1 \x1 \y0 \x0 }
    connect \S \s2
    connect \Y \r
  end
  cell $pmux \t_sel
    parameter \WIDTH 4
    parameter \S_WIDTH 5
    connect \A 4'0000
    connect \B { \y0 \x1 \y1 \x0 \y0 }
    connect \S \s2
    connect \Y \t
  end
end
'''
        log = self.run_yosys(source, "pmux_opt -inspect; pmux_opt; check -assert")
        self.assertEqual(log.count("PMUX_OPT swapped_lane_pairs=2"), 2)

    def test_pairing_respects_keep_group_and_selection(self):
        source = paired_fixture()
        output = self.run_yosys(source, "pmux_opt; check -assert; write_json optimized.json")
        self.assertIn("swapped_lane_pairs=2", output)
        mod = json.loads((self.work / "optimized.json").read_text())["modules"]["pair_index"]
        self.assertEqual(mod["cells"]["protected"]["type"], "$pmux")
        self.assertEqual(mod["cells"]["protected"]["attributes"]["keep"], "00000000000000000000000000000001")
        # A successful pair tree-maps all non-keep PMUXes in this module.
        self.assertNotIn("unrelated", mod["cells"])
        self.assertEqual(sum(cell["type"] == "$pmux" for cell in mod["cells"].values()), 1)
        # Selecting one cell alone must not pair it with a nonselected peer.
        selected = self.run_yosys(source, "pmux_opt pair_index/p; write_json selected.json")
        self.assertIn("swapped_lane_pairs=0", selected)
        mod = json.loads((self.work / "selected.json").read_text())["modules"]["pair_index"]
        self.assertEqual(mod["cells"]["q"]["type"], "$pmux")
        self.assertEqual(mod["cells"]["unrelated"]["type"], "$pmux")

    def test_multiple_groups_preserve_function(self):
        self.run_yosys(paired_fixture(),
            "hierarchy -top pair_index; design -save original; "
            "pmux_opt; rename pair_index gate; design -stash optimized; "
            "design -copy-from original -as gold pair_index; "
            "design -copy-from optimized -as gate gate; "
            "miter -equiv -ignore_gold_x -flatten gold gate miter; hierarchy -top miter; "
            "techmap; opt; sat -verify -prove trigger 0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
