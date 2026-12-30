"""Check that the Linux RSS meter excludes parent and child allocations."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if not sys.platform.startswith('linux'):
        parser.error('The RSS meter requires Linux procfs and LD_PRELOAD')
    with tempfile.TemporaryDirectory() as temp:
        meter = Path(temp) / 'meter.so'
        subprocess.run(['cc', '-shared', '-fPIC', Path(__file__).with_name('main_rss.c'),
                        '-o', meter], check=True)
        parent = bytearray(110_000_000)
        env = dict(os.environ, LD_PRELOAD='./meter.so')
        for own, lower, upper in [(0, 1000, 40000), (55_000_000, 50000, 90000)]:
            command = (
                'import os, subprocess, sys\n'
                f'x = bytearray({own})\n'
                'assert not os.getenv("LD_PRELOAD")\n'
                'subprocess.run([sys.executable, "-B", "-c", "x = bytearray(90000000)"], check=True)\n'
            )
            log = subprocess.check_output([sys.executable, '-B', '-c', command], cwd=temp,
                                          env=env, stderr=subprocess.STDOUT, text=True)
            peaks = re.findall(r'^MAIN_YOSYS_PEAK_KIB=(\d+)$', log, re.M)
            if len(peaks) != 1 or not lower < int(peaks[0]) < upper:
                raise RuntimeError(f'Unexpected peak for {own} bytes: {log}')
            print(own, log.strip())
        del parent


if __name__ == '__main__':
    main()
