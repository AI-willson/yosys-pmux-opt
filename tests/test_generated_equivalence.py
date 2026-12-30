"""SAT checks for generated PMUX columns, tapped priority chains and swapped lanes."""
import random
import unittest

if __package__:
    from .yosys_test import YosysTest
else:
    from yosys_test import YosysTest


def bits(items):
    """Render an LSB-first list of RTLIL bits."""
    return "{ " + " ".join(reversed(items)) + " }"


def pmux_case(rng):
    width = rng.randint(2, 8)
    lanes = rng.randint(1, 6)
    sources = [f"\\d [{i}]" for i in range(16)] + ["1'0", "1'1", "1'x"]
    columns = []
    for index in range(width):
        if index and rng.randrange(3) == 0:
            columns.append(rng.choice(columns))
        else:
            columns.append(tuple(rng.choice(sources) for _ in range(lanes + 1)))
    a = bits([column[0] for column in columns])
    b = bits([column[lane + 1] for lane in range(lanes) for column in columns])
    return rf"""module \trial
  wire width 16 input 1 \d
  wire width {lanes} input 2 \s
  wire width {width} output 3 \y
  cell $pmux \selector
    parameter \WIDTH {width}
    parameter \S_WIDTH {lanes}
    connect \A {a}
    connect \B {b}
    connect \S \s
    connect \Y \y
  end
end
"""


def priority_case(rng):
    width = rng.randint(2, 7)
    lanes = rng.randint(3, 7)
    tap = rng.randrange(1, lanes - 1)
    lines = [
        r"module \trial",
        f"  wire width {(lanes + 1) * width} input 1 \\d",
        f"  wire width {lanes} input 2 \\s",
        f"  wire width {width} output 3 \\y",
        f"  wire width {width} output 4 \\tap",
    ]
    for lane in range(lanes - 1):
        lines.append(f"  wire width {width} \\w{lane}")
    for lane in range(lanes):
        lower = f"\\d [{width - 1}:0]" if lane == 0 else f"\\w{lane - 1}"
        upper = f"\\d [{(lane + 2) * width - 1}:{(lane + 1) * width}]"
        output = r"\y" if lane == lanes - 1 else f"\\w{lane}"
        lines.extend([
            f"  cell $mux \\c{lane}",
            f"    parameter \\WIDTH {width}",
            f"    connect \\A {lower}",
            f"    connect \\B {upper}",
            f"    connect \\S \\s [{lane}]",
            f"    connect \\Y {output}",
            "  end",
        ])
    lines.extend([f"  connect \\tap \\w{tap}", "end", ""])
    return "\n".join(lines)


def swapped_case(rng):
    width = rng.randint(2, 5)
    lanes = rng.randint(4, 8)
    order = list(range(lanes))
    rng.shuffle(order)
    q_order = list(range(lanes))
    for pair in range(2):
        i, j = order[2 * pair:2 * pair + 2]
        q_order[i], q_order[j] = q_order[j], q_order[i]
    lines = [
        r"module \trial",
        f"  wire width {lanes * width} input 1 \\d",
        f"  wire width {lanes} input 2 \\s",
        f"  wire width {width} output 3 \\p",
        f"  wire width {width} output 4 \\q",
    ]
    for name, branch_order in (("p", list(range(lanes))), ("q", q_order)):
        branch_bits = [f"\\d [{lane * width + bit}]" for lane in branch_order for bit in range(width)]
        lines.extend([
            f"  cell $pmux \\{name}_sel",
            f"    parameter \\WIDTH {width}",
            f"    parameter \\S_WIDTH {lanes}",
            f"    connect \\A {width}'" + "0" * width,
            f"    connect \\B {bits(branch_bits)}",
            r"    connect \S \s",
            f"    connect \\Y \\{name}",
            "  end",
        ])
    lines.extend(["end", ""])
    return "\n".join(lines)


class GeneratedEquivalenceTests(YosysTest):
    def prove(self, circuit):
        log = self.run_yosys(circuit,
            "hierarchy -top trial; design -save original; pmux_opt; rename trial gate; "
            "design -stash optimized; design -copy-from original -as gold trial; "
            "design -copy-from optimized -as gate gate; "
            "miter -equiv -ignore_gold_x -flatten gold gate miter; "
            "hierarchy -top miter; techmap; opt; sat -verify -prove trigger 0")
        self.assertIn("SUCCESS!", log)
        return log

    def test_generated_pmux_columns(self):
        rng = random.Random(2026092401)
        changed = 0
        for case in range(12):
            with self.subTest(case=case):
                log = self.prove(pmux_case(rng))
                changed += "candidates=1" in log
        self.assertGreater(changed, 0, "Generated cases never exercised column sharing")

    def test_generated_priority_chains_with_observed_taps(self):
        rng = random.Random(2026092402)
        for case in range(8):
            with self.subTest(case=case):
                self.assertIn("priority_chains=1", self.prove(priority_case(rng)))

    def test_generated_swapped_pairs(self):
        rng = random.Random(2026092403)
        for case in range(6):
            with self.subTest(case=case):
                self.assertIn("swapped_lane_pairs=2", self.prove(swapped_case(rng)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
