# yosys-pmux-opt

`pmux_opt` is a built-in Yosys pass that merges identical `$pmux` columns,
propagates equality constants into selected branches and shares swapped lanes
between combinationally independent multiplexers. It can also hoist operand
selection to share at least four eligible unsigned `$alu` cells of equal
width (8–256 bits) in a pure `$pmux` tree.

For priority chains of at least three muxes with a zero default, the pass
masks each branch and combines the results in a balanced OR tree. This
rewrite assumes **binary selectors**. With an unknown selector,
`X ? 1 : 1` yields `1`, while
`(X & 1) | (~X & 1)` yields `X`. Use `-preserve-priority` to keep the chains
intact. Use `-inspect` to report opportunities without rewriting, or
`-rom-order <digits>` to permute address bits and contents of constant
asynchronous ROMs together.

The patch runs `pmux_opt -init-zero` immediately after `proc` in `synth_intel`.
**Unspecified register bits start at zero.** Explicit initial bits and reset
logic are preserved. The main `pmux_opt` stage runs before `map_bram` and
leaves the default ABC9 mapping script unchanged.

## Build on Linux or WSL

Start at this repository's root with Git, CMake 3.28 or later, Ninja, a C
compiler, a C++20 compiler and the upstream Yosys build dependencies.
Use Python 3.11 or later for the scripts. Build upstream Yosys `d0e71cfb7`
first, then reuse the same build tree and ABC binary for the patched install.

```sh
set -e
git clone https://github.com/YosysHQ/yosys.git build/yosys
git -C build/yosys checkout --detach d0e71cfb7bcafe2b437f3edc1789b69e99ecd55a
git -C build/yosys submodule update --init --recursive
cmake -S build/yosys -B build/obj -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DYOSYS_WITHOUT_SLANG=ON -DYOSYS_WITHOUT_TCL=ON \
  -DYOSYS_WITHOUT_EDITLINE=ON -DYOSYS_WITHOUT_READLINE=ON \
  -DYOSYS_ENABLE_UNIT_TESTS=OFF -DYOSYS_USE_BUNDLED_LIBS=ON
cmake --build build/obj --parallel
cmake --install build/obj --prefix "$PWD/build/baseline"

git -C build/yosys apply --check "$PWD/patches/yosys_pmux_opt.patch"
git -C build/yosys apply "$PWD/patches/yosys_pmux_opt.patch"
cp src/pmux_opt.cc build/yosys/passes/opt/
cmake -S build/yosys -B build/obj
cmake --build build/obj --parallel
cmake --install build/obj --prefix "$PWD/build/optimized"
build/optimized/bin/yosys -p 'help pmux_opt'
```

## Benchmark provenance

The four `test*.v` files in [basic](benchmarks/basic/) and five
`pmux_case*.v` files in [pmux_cases](benchmarks/pmux_cases/) are public
third-party RTL fixtures kept unmodified so synthesis and proof hashes can
be reproduced. [.gitattributes](.gitattributes) disables text conversion for
these files, preserving their original CRLF bytes for the `rtl_sha256` hashes
in [proof_results.json](results/proof_results.json).

Two source quirks are preserved. In `test2`, the sensitivity list omits
`d` and `datad`, so event-driven simulation can differ from the combinational
logic Yosys infers. In `test4`, the active-low asynchronous reset branch
leaves `datain_5bis7` unassigned. Asserting reset does not clear that bit.

## Test and evaluate

Run the data checks alone with `python -B -m unittest discover -s tests -p test_evaluation.py`.
For the full suite, set `PMUX_YOSYS` to the patched executable. The tests
otherwise use `yosys` on `PATH`.

```sh
export PMUX_YOSYS="$PWD/build/optimized/bin/yosys"
python -B -m unittest discover -s tests -v
python -B scripts/check_area.py build out/area
```

The area run uses the nine default-parameter tops in `benchmarks/basic/`
and `benchmarks/pmux_cases/`. It checks that resuming synthesis from the
post-ABC9 checkpoint produces the same Verilog as a complete run. Each
evaluation command requires a fresh output directory.

For proofs, put a compatible `yosys`, `eqy`, `sby`, `yosys-smtbmc` and `z3`
on `PATH`. Measurement uses `cc`, Linux procfs and a dynamically linked Yosys.

```sh
python -B scripts/prove.py out/area out/proof
python -B scripts/test_meter.py
python -B scripts/measure.py build out/area out/measure
```

Compare `out/area/areas.json`, `out/proof/proof_results.json` and
`out/measure/efficiency.json` with the recorded files in [results/](results/).

## Recorded results

The [recorded JSON files](results/) date from 2026-11-02, before the
swapped-lane cycle guard and removal of an unused mapping hint. Neither
change is expected to alter the mapped logic of these nine combinationally
acyclic designs. A fresh Linux or WSL run is pending.

Both builds used `synth_intel -family cycloneiv` with default ABC9. The
**22.25%** mean reduction measures the combined effect of `-init-zero` and
the main `pmux_opt` pass on Cyclone IV (`priority_zero`). The run included
no initialization-only ablation. Logic counts include `cycloneiv_lcell_comb`
and `$not` and exclude registers. Seven cases improved, two were unchanged,
and EQY passed **9/9**. The largest increases were **+3.82%** in wall time
and **+3.41%** in peak RSS.

| Top | Baseline | Optimized | Reduction | Wall time Δ | Peak RSS Δ | EQY |
| --- | ---: | ---: | ---: | ---: | ---: | :---: |
| test1 | 288 | 191 | 33.68% | +1.37% | -4.08% | PASS |
| test2 | 25 | 16 | 36.00% | -0.49% | +0.03% | PASS |
| test3 | 13 | 12 | 7.69% | +1.27% | +3.28% | PASS |
| test4 | 36 | 36 | 0.00% | -3.41% | +3.41% | PASS |
| pmux_case01_balanced | 426 | 259 | 39.20% | -26.88% | -5.49% | PASS |
| pmux_case02_pipeline | 450 | 447 | 0.67% | +3.82% | +1.05% | PASS |
| pmux_case03_crossbar | 408 | 408 | 0.00% | -1.11% | +2.59% | PASS |
| pmux_case04_feedback | 368 | 197 | 46.47% | -18.93% | -4.13% | PASS |
| pmux_case05_nested | 413 | 262 | 36.56% | -24.92% | -6.36% | PASS |

Reduction is `100 × (baseline − optimized) / baseline`, averaged equally
across cases. Time and RSS deltas use the opposite sign, so negative values
mean lower usage. The recorded run used ten baseline warm-ups on `test1`
and one baseline/optimized pair per case. Timing and memory vary by host.
Use `--pairs N` with `measure.py` to compare totals over N pairs. Peak RSS
covers the main Yosys process only.

EQY compares Yosys-elaborated RTL against the optimized LUT network before
`map_cells`, with unspecified register bits initialized to zero on both
sides. The proof checks the supported `dffeas` pin settings before using
the [functional model](scripts/proof_tools/cells_formal.v). The feedback
case matches all top-level ports so an unused internal data input on a
disabled cycle can differ.

## License

The pass, integration patch, scripts and tests use the [ISC license](LICENSE).
The license and copyright claim exclude the third-party benchmark fixtures.
