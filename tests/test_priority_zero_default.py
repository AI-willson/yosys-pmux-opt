"""Check zero-default priority lowering with the real built-in PMUX pass.

The SAT checks allow every binary selector combination, including several
simultaneously asserted selectors.  They do not claim four-state equivalence.
"""

import json
import math
import unittest

if __package__:
    from .yosys_test import YosysTest
else:
    from yosys_test import YosysTest


def priority_fixture(width=5, lanes=4, fallback=None, name="trial", keep=False, taps=False):
    """Build a mux chain with independently driven data and select inputs."""
    if fallback is None:
        fallback = f"{width}'" + "0" * width
    lines = [
        f"module \\{name}",
        f"  wire width {width * lanes} input 1 \\d",
        f"  wire width {lanes} input 2 \\s",
        f"  wire width {width} input 3 \\base",
        f"  wire width {width} output 4 \\y",
    ]
    for lane in range(lanes - 1):
        port = f" output {lane + 5}" if taps else ""
        lines.append(f"  wire width {width}{port} \\w{lane}")
    for lane in range(lanes):
        lower = fallback if lane == 0 else f"\\w{lane - 1}"
        upper = f"\\d [{(lane + 1) * width - 1}:{lane * width}]"
        output = r"\y" if lane == lanes - 1 else f"\\w{lane}"
        if keep:
            lines.append("  attribute \\keep 1")
        lines.extend([
            f"  cell $mux \\c{lane}",
            f"    parameter \\WIDTH {width}",
            f"    connect \\A {lower}",
            f"    connect \\B {upper}",
            f"    connect \\S \\s [{lane}]",
            f"    connect \\Y {output}",
            "  end",
        ])
    return "\n".join(lines + ["end", ""])


class PriorityZeroDefaultTests(YosysTest):
    def transform(self, circuit, command="pmux_opt"):
        log = self.run_yosys(circuit, command + "; opt_clean; check -assert; select *; write_json out.json")
        return json.loads((self.work / "out.json").read_text())["modules"], log

    def test_zero_default_avoids_pmux_default_guard(self):
        modules, log = self.transform(priority_fixture())
        self.assertFalse(any(c["type"] == "$pmux" for c in modules["trial"]["cells"].values()))
        self.assertIn("PMUX_OPT priority_chains=1", log)
        self.assertIn("PMUX_OPT zero_default_chains=1", log)

    def test_zero_default_preserves_every_binary_priority_combination(self):
        for width, lanes in ((2, 3), (5, 4), (7, 7), (3, 9)):
            with self.subTest(width=width, lanes=lanes):
                log = self.run_yosys(priority_fixture(width, lanes),
                    "hierarchy -top trial; design -save original; pmux_opt; "
                    "rename trial gate; design -stash optimized; "
                    "design -copy-from original -as gold trial; "
                    "design -copy-from optimized -as gate gate; "
                    "miter -equiv -flatten gold gate miter; hierarchy -top miter; "
                    "sat -enable_undef -set-def-inputs -verify -prove trigger 0")
                self.assertIn("SUCCESS!", log)

    def test_wide_or_tree_depth_is_balanced(self):
        lanes = 7
        modules, _ = self.transform(priority_fixture(3, lanes))
        module = modules["trial"]
        ors = {tuple(c["connections"]["Y"]): c["connections"]
               for c in module["cells"].values() if c["type"] == "$or"}
        self.assertEqual(len(ors), lanes - 1)

        def depth(signal):
            cell = ors.get(tuple(signal))
            return 0 if cell is None else 1 + max(depth(cell["A"]), depth(cell["B"]))

        self.assertEqual(depth(module["ports"]["y"]["bits"]), math.ceil(math.log2(lanes)))

    def test_nonzero_mixed_unknown_and_variable_defaults_keep_existing_path(self):
        for fallback in ("3'111", "3'001", "3'00x", "3'xxx", r"\base"):
            with self.subTest(fallback=fallback):
                modules, _ = self.transform(priority_fixture(3, 4, fallback))
                self.assertEqual(modules["trial"]["cells"]["c3"]["type"], "$pmux")

    def test_keep_cells_are_preserved(self):
        modules, _ = self.transform(priority_fixture(3, 4, keep=True))
        cells = modules["trial"]["cells"]
        self.assertEqual(len(cells), 4)
        for cell in cells.values():
            self.assertEqual(cell["type"], "$mux")
            self.assertEqual(int(cell["attributes"]["keep"], 2), 1)

    def test_selection_preserves_unselected_module(self):
        circuit = priority_fixture(3, 4) + priority_fixture(3, 4, name="untouched")
        modules, _ = self.transform(circuit, "pmux_opt trial")
        self.assertFalse(any(c["type"] == "$pmux" for c in modules["trial"]["cells"].values()))
        self.assertEqual([c["type"] for c in modules["untouched"]["cells"].values()], ["$mux"] * 4)

    def test_inspect_preserves_zero_default_chain(self):
        self.run_yosys(priority_fixture(),
            "write_json before.json; pmux_opt -inspect; write_json after.json")
        before = json.loads((self.work / "before.json").read_text())["modules"]
        after = json.loads((self.work / "after.json").read_text())["modules"]
        self.assertEqual(after, before)

    def test_preserve_priority_keeps_topology_and_observed_intermediate_outputs(self):
        for fallback in ("3'000", "3'101", "3'00x", r"\base"):
            with self.subTest(fallback=fallback):
                log = self.run_yosys(priority_fixture(3, 4, fallback, taps=True),
                    "write_json before.json; pmux_opt -preserve-priority; write_json after.json")
                before = json.loads((self.work / "before.json").read_text())["modules"]
                after = json.loads((self.work / "after.json").read_text())["modules"]
                self.assertEqual(after, before)
                self.assertIn("w1", after["trial"]["ports"])
                self.assertIn("PMUX_OPT priority_chains=0", log)
                self.assertIn("PMUX_OPT zero_default_chains=0", log)

    def test_user_abc9_script_is_preserved(self):
        for option in ("", " -preserve-priority", " -inspect"):
            with self.subTest(option=option):
                self.run_yosys(priority_fixture(),
                    f'scratchpad -set abc9.script "+&sweep; &if -v"; pmux_opt{option}; '
                    'scratchpad -assert abc9.script "+&sweep; &if -v"; '
                    'scratchpad -assert-unset abc9.verify')

    def test_preserve_priority_keeps_multihot_and_tap_semantics(self):
        for fallback in ("3'000", r"\base"):
            with self.subTest(fallback=fallback):
                log = self.run_yosys(priority_fixture(3, 4, fallback, taps=True),
                    "hierarchy -top trial; design -save original; pmux_opt -preserve-priority; "
                    "rename trial gate; design -stash optimized; "
                    "design -copy-from original -as gold trial; "
                    "design -copy-from optimized -as gate gate; "
                    "miter -equiv -flatten gold gate miter; hierarchy -top miter; "
                    "sat -enable_undef -set-def-inputs -verify -prove trigger 0")
                self.assertIn("SUCCESS!", log)

    def test_preserve_priority_inspection_keeps_topology(self):
        self.run_yosys(priority_fixture(3, 4, taps=True),
            "write_json before.json; pmux_opt -preserve-priority -inspect; write_json after.json")
        before = json.loads((self.work / "before.json").read_text())["modules"]
        after = json.loads((self.work / "after.json").read_text())["modules"]
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
