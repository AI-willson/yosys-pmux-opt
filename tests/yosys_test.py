"""Run the built-in pass on temporary designs with the patched Yosys binary."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class YosysTest(unittest.TestCase):
    def setUp(self):
        binary = os.environ.get('PMUX_YOSYS', 'yosys')
        self.binary = Path(binary).resolve() if os.path.dirname(binary) else binary
        tmp = ROOT / 'tmp'
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp)))

    def yosys(self, commands, *, timeout=60):
        result = subprocess.run(
            [self.binary, '-Q', '-T', '-p', commands], cwd=self.work,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
        )
        self.assertEqual(result.returncode, 0, result.stdout[-3500:] + result.stderr)
        return result.stdout

    def run_yosys(self, circuit, commands, frontend='rtlil'):
        name = 'input.v' if frontend == 'verilog' else 'input.il'
        (self.work / name).write_text(circuit, encoding='utf-8')
        return self.yosys(f'read_{frontend} {name}; {commands}')
