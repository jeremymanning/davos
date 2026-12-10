# Spike: a renaming method robust enough to productize "bubbles"

Date: 2026-12-09. Throwaway spike. Real installs, real builds, real imports, no mocks. Every scenario ran in its own subprocess, so a segfault would show as `rc=-11` (none did in the final runs).

Builds on `../spike-shading/RESULTS.md` (byte renaming, `npv01`/`npv02`) and `../spike-multiversion/RESULTS.md` (sys.modules swapping / helper process).

## TL;DR

- **Recommended: "reference-aware binary renaming" (hybrid of A + B) plus a mandatory validation step.** It works on **Linux x86_64 (Docker `python:3.12-slim --platform linux/amd64`, emulated) and macOS arm64 for the full stack** (numpy, pandas, scikit-learn, scipy, matplotlib) in both version sets, loaded side by side in one process:
  - old set: numpy 1.26.4, pandas 2.1.4, scikit-learn 1.3.2, scipy 1.11.4, matplotlib 3.8.4
  - new set: numpy 2.5.5, pandas 3.1.2, scikit-learn 1.10.0, scipy 1.18.1, matplotlib 3.11.2
- **The Linux `to_numpy` blocker is solved (method B, implemented).** For each name occurrence in an ELF `.so`, every reference into the containing string is found (`R_X86_64_RELATIVE` addends, RELR slots, RIP-relative `disp32` operands verified with capstone). When references disagree ("to_numpy\0" also serving as "numpy\0"), the bytes stay, a renamed copy of the string is appended after a read-only `PT_LOAD` segment, and only the references that want the rename are redirected. Needed in 3 pandas modules per set; no LIEF needed.
- **Method A (runtime routing) cannot be the primary mechanism.** Measured: Cython's Python-level imports never call `builtins.__import__` (they read `sys.modules` and call `PyImport_ImportModuleLevelObject`); Cython's cimport/type imports and numpy's `import_array` do call `__import__`, but with the globals of `importlib._bootstrap`, not of the extension. Stack-walking to importlib's `exec_module` frame attributes 100% of init-time C imports (66/66) but nothing that happens lazily after import. Useful only as a guard, not as routing.
- **Method C (rename the sdist, then build) works and is the cleanest for C code**: renamed numpy 1.26.4 and pandas 2.1.4 built and passed smoke tests on both platforms; the renamed pandas test subset shows the same failures as the plain install. Cost: compilers and minutes per package (mac: numpy 31 s, pandas 40 s on 12 cores; emulated amd64: numpy 179 s, pandas 144 s), and every package's build system needs individual handling (3 build fixes were needed for 2 packages).
- **Validation catches what import tests miss.** Import-all (with a blocker that makes any import of a plain name fail) plus a fixed subset of each package's own tests, diffed against the same subset on the unrenamed install. The earlier `to_numpy` bug in both of its forms is caught: the "unpatched" form by import-all, the "renamed `to_numpy`" form **only** by the test subset (import-all passes). The validation also caught a real leak on macOS (below), which was then fixed.
- **Cross-bubble data fixed:** datetime64/timedelta64 units now survive (renaming `__array_struct__` per bubble); all 10 dtype cases convert both ways. pandas objects cross bubbles with a small runtime shim (`bridge.py`): `np2.asarray(df1)`, `pd2.DataFrame(df1)`, `pd1.DataFrame(df2)`, `pd2.concat([df2, df1])` all work with labels and dtypes kept. `DataFrame.plot` works in both bubbles. Pickling within each bubble works.
- **Still failing / limits:** `np2.dtype(a1.dtype)` (TypeError, safe); pickles written by plain numpy do not load into a bubble without a module remap; libraries that recognize arrays by module name (`pytest.approx`) do not treat bubble arrays as numpy arrays; the Cython ≥3.1 string tables of the new set still need an identifier heuristic (their length index is built from code immediates, not stored as data); the Mach-O side is still regex-based (macOS ld64 does not tail-merge, so no conflicts were found there).

## Method comparison

| method | Linux x86_64 full stack | macOS arm64 full stack | robustness | cost per bubble |
|-|-|-|-|-|
| previous spike: byte regex (`shade.py`) | **FAIL** pandas: `ModuleNotFoundError: No module named 'numpy'` (to_numpy tail merge) | OK | heuristic everywhere | 48–67 s mac |
| **A/B hybrid "refs" (`shade2.py` + `elfpatch.py`)** | **OK** (all scenarios; test subsets = plain baseline except by-design items) | **OK** (same) | ELF plain strings: exact (reference-aware); Cython ≥3.1 tables: heuristic; Mach-O: heuristic | Linux (emulated) A 34–47 s, B 70–120 s; mac A 62–103 s, B 87–113 s |
| A alone (runtime routing of leftover `numpy` imports) | not viable as routing: C imports arrive with importlib's globals, Cython Python-level imports bypass `__import__` | same | init-time only (stack walk) | 0 |
| B alone with LIEF section add | not needed: free bytes after a read-only `PT_LOAD` sufficed in every conflict file (2–3.8 KB gap available; redirect never failed) | n/a | exact | included above |
| C: rename sdist, then build | **OK** numpy 1.26.4 + pandas 2.1.4 (smoke) | **OK** numpy + pandas (smoke + pandas test subset = plain) | no binary heuristics; per-package build quirks | needs gcc/clang; numpy 31 s / pandas 40 s (mac, 12 cores); numpy 179 s / pandas 144 s (amd64 emulated, 12 cores) |

## How the recommended method works (`shade2.py`, `elfpatch.py`, `elfrefs.py`)

1. **`.py` files**: identifier-bounded rename in code and strings (as before), with AST-based exceptions:
   - a bare name used as a subscript key is not renamed (`config["plotting"]["matplotlib"]`): this fixed `DataFrame.plot`. `sys.modules["numpy"]` is still renamed.
   - a bare dict-literal key is not renamed only if the same key is also read by subscript in that file (scipy: `{"numpy": cap}` ... `capabilities['numpy']`); otherwise it is renamed (scipy.fft: `{'scipy': backend}` ... `set_global_backend('scipy')`).
   - Each of those two rules was found by a failure: the first fix alone broke scipy (`KeyError: 'numpy'`), then the dict rule alone broke `scipy.fft` (`ValueError: Unknown backend scv01`). This part stays heuristic.
2. **ELF `.so` (Linux)**: Cython ≥3.1 compressed tables (LZSS exact-length re-encode, zlib re-compress) as in the previous spike; then for every plain occurrence in `.rodata`/`.data.rel.ro`/`.data`:
   - find all references into the containing string: `R_X86_64_RELATIVE` addends in `.rela.dyn` (plus `R_X86_64_64` with a defined symbol, plus DT_RELR slots), and RIP-relative `disp32` operands found by a vectorised scan of executable sections and verified by decoding the instruction with capstone;
   - per reference decide whether the string *as seen from it* names the module (prefix empty or ending in a non-identifier char other than `.`, next char not an identifier char; Cython mangling `5numpy_` also counts);
   - all agree → patch in place; none → keep; disagree → keep the bytes, append a renamed copy after the end of a read-only `PT_LOAD` (grow `p_filesz`/`p_memsz`), redirect the wanting references;
   - uncompressed Cython ≥3.1 tables (≥128-byte separator-less region in a Cython 3.1+ module) use the identifier heuristic with protected identifiers;
   - inside every table (compressed or not) the exact dotted names of real modules of the renamed packages (collected from the file tree) are renamed whatever bytes surround them.
   - `.libs` dirs are copied under their original names (RPATH in `.dynstr` is not touched).
3. **Mach-O (macOS)**: regex path from the previous spike, plus: exact dotted names of real modules of the renamed packages are renamed even when the preceding byte is data, not NUL.
4. **Protocol attributes renamed per bubble** (`__array_ufunc__`, `__array_function__`, `__array_wrap__`, `__array_priority__`, `__array_prepare__`, `__array_struct__` → `__arr_*0N__`, same length), in both bubbles.
5. macOS: ad hoc `codesign` of every modified binary.

## ELF reference analysis: what the linker actually shares (`elfscan.py`, `logs/linux_elfscan.txt`)

Every plain occurrence of the 8 package names in loaded data of all Linux `.so` files:

| set | files | scan time (emulated) | safe to rename in place | keep | **conflicting references** |
|-|-|-|-|-|-|
| old (A) | 279 | 26 s | 11 286 | 5 224 | 4: `to_numpy` in `pandas/_libs/tslibs/{timestamps,nattype,timedeltas}` (3 refs to "to_numpy", **16** `lea` refs to the "numpy" tail), plus 1 false positive in numpy's `_multiarray_umath` (`numpy_dltensor` after a jump table) |
| new (B) | 265 | 22 s | 10 874 | 300 | 3: the same three pandas modules (1 `lea` ref to the tail each) |

Patch result: A 16 124 in place, 48 references redirected, 109 kept; B 9 775 in place, 3 redirected, 55 kept, 1 323 renames inside uncompressed Cython 3.3 tables, 50 LZSS + 130 zlib compressed tables (74 split heuristically, 101 by length index). `redirect_failed: []` in both.

The uncompressed-table case was found the hard way: the first Linux build of set B leaked `import numpy` from `npv02.random._sfc64` (its table reads `...msnpnumpynumpy.random._sfc64pop...`). Disassembly shows Cython 3.3 builds `str_length_index` on the stack with immediates (`and eax,0xffffff80; or eax,0x13; mov byte ptr [rsp+0x44],al` per entry), so the segmentation is not recoverable as data.

## Method A: what an import hook can see (`probe_import_paths.py`, `probe_stackwalk.py`, macOS, plain pandas 2.1.4)

- Cython 3.3 `ImportExport.c`: `__Pyx__Import` first calls `PyImport_GetModule(qualname)` (a `sys.modules` lookup), then `PyImport_ImportModuleLevelObject(name, moddict, empty_dict, from_list, level)`. Type/function imports are generated as `PyImport_ImportModule("numpy")` (`ModuleNode.py`: `'%s = PyImport_ImportModule(%s); ...'`).
- Measured while importing pandas with numpy already loaded, then using it: 35 `__import__("numpy")` and 31 `__import__("numpy.core._multiarray_umath")` calls came from compiled modules, **all with `globals.__name__ == 'importlib._bootstrap'`**. The meta_path finder saw nothing (all `sys.modules` hits).
- Walking up to importlib's `exec_module` / `_load_unlocked` frame and reading its `module` local attributed all of them to the initialising extension (35 distinct modules, 0 unattributed).
- Conclusion: a scoped `sys.modules` overlay during each bubble extension's `exec_module` can route init-time imports; lazy C-level imports after init (numpy's `npy_cache_import`, Cython function-level imports) cannot be attributed. Python-level imports from `.py` files arrive with the caller's globals and can be routed. Use A as a guard ("never resolve a plain name for bubble code"), not as the renaming mechanism.

## Scenario results (`scen_bubble.py`; logs `logs/{lx,mac}_r4*`, `logs/mac_final*`)

| scenario | Linux x86_64 | macOS arm64 | detail |
|-|-|-|-|
| import both full stacks, no plain names in `sys.modules`, `Timestamp/Timedelta/NaT.to_numpy` exist in both | OK | OK | versions `1.26.4 2.5.5 2.1.4 3.1.2 1.3.2 1.10.0 1.11.4 1.18.1 3.8.4 3.11.2` |
| within each bubble: LR/KMeans/HGB fit, `scipy.linalg.det`, `stats.norm`, `sparse.linalg.spsolve`, `optimize.minimize`, `signal.butter`, groupby/describe/to_csv/to_json, dt accessor, **`DataFrame.plot`** + savefig | OK both bubbles | OK both bubbles | PNGs checked by eye (`df_plot_1.png`, `df_plot_2.png`: correct line with date axis) |
| pickle within each bubble (ndarray, scalar, `dtype('M8[D]')`, Generator, DataFrame with datetimes, Timestamp, categorical Series, fitted LogisticRegression) | OK | OK | pickles reference `npv0N`/`pdsv0N`/`sklv00N` |
| cross ops: `np2.add(a1,a1)`, `np1.add(a2,a2)`, `np2.sqrt(a1)`, `a1+a2`, `a2+a1`, `np2.concatenate([a1,a2])`, `np2.dot`, `a2[a1>2]`; sklearn-B fit on numpy-1 X (0.98) | OK, no segfault | OK | |
| `np2.dtype(a1.dtype)` | TypeError `Cannot interpret 'dtype('float64')' as a data type` | same | safe; `np2.dtype(a1.dtype.str)` works |
| dtypes both directions via `asarray`: datetime64[D], datetime64[ns], timedelta64[s], structured, object, unicode, bytes, float16, `>f8`, bool | **all 20 OK** (unit kept) | **all 20 OK** | previous spike: unit silently dropped. Cause: `__array_struct__` has no descr for datetimes; renaming it per bubble makes conversion use `__array_interface__` (`<M8[D]`) |
| pandas across bubbles, no shim: `np2.asarray(df1)`, `np2.asarray(df1.t)`, `np1.asarray(df2)`, `np2.add(s1,1)`, `pd2.DataFrame(df1)`, `pd1.DataFrame(df2)`, `pd2.concat([df2,df1])` | ValueError `object __array__ method not producing an array` | same | `pd2.Series(df1.a)` and `df2.a + df1.a` work without the shim |
| same, **with `bridge.install(...)`** | **all OK** | **all OK** | `pd2.DataFrame(df1)` keeps columns `['a','b','t']`, dtypes `float64,int64,datetime64[ns]`, index; `np2.asarray(df1.t)` → `datetime64[ns]`; `np2.add(df1.a,1)` returns an ndarray (not a Series) |
| **plain numpy 2.5.5 + pandas 3.1.2 imported first**, then the bubbles | OK | OK | bubble Timestamp.to_numpy returns `npv01` types; no bubble module references plain numpy/pandas |

## Validation step (`validate.py`; logs `logs/{lx,mac}_validate*`)

1. **import-all** in a fresh process with a `sys.meta_path` blocker that raises `ImportError("bubble imported plain numpy")` for any plain name, then a `sys.modules` leak check.
2. **test subset** of each package's own suite against the renamed package (bubble built with `SHADE_KEEP_TESTS=1`), **diffed against the same subset on the unrenamed install** (`failcmp.py`): numpy `test_datetime`, `test_linalg`, `test_function_base`, `test_generator_mt19937`; pandas `tests/scalar`, `tests/tslibs`, `frame/methods/test_to_numpy.py`, `plotting/frame/test_frame.py`, `groupby/test_groupby.py`; sklearn `test_validation`, `test_logistic`, `test_k_means`; scipy `linalg/test_basic`, `fft/test_backend`, `fft/test_basic`, `stats/test_distributions`. matplotlib's wheel has no baseline images, so its tests cannot run (`OSError: The baseline image directory does not exist`).

Final runs (`logs/lx_validate_A`, `logs/lx_validate3_B`, `logs/mac_validate4_{A,B}`, baselines `logs/*_validate_plain_*`):

| bubble | platform | import-all (blocker on) | numpy subset: new failures vs plain | pandas subset: new failures vs plain | sklearn / scipy subsets |
|-|-|-|-|-|-|
| A (old set) | Linux | 1482 modules, 0 leaks; 4 failures, all also in plain (`_umath_tests` RuntimeError, missing Jinja2) | 1 of 1870: `test_datetime.py::test_pickle` (by design: legacy pickle of `numpy.core.multiarray`) | **0** (148 environment failures in both: dateutil 4.0 timezones) | 708 passed / 2150 passed, 0 failed |
| A | macOS | same | same 1 | **0** (147 in both) | 708 / 2149 passed, 0 failed |
| B (new set) | Linux | 1616 modules, 0 leaks; 2 failures, both also in plain (Jinja2) | 3 of 2705: `test_pickle`, `test_legacy_pickle[121,126]` (by design) | 2 of 7679: `test_scatterplot_datetime_y_data[None, US/Pacific]` (test-harness: `pytest.approx` does not recognise `npv02.ndarray` as an array, `ValueError: The truth value of an array ... is ambiguous`) | 1082 / 6376 passed, 0 failed |
| B | macOS | same | same 3 | same 2 of 8216 | 1075 / 6376 passed, 0 failed |

Leaks the validation found during the spike (all fixed and re-validated):
- Linux B, first build: `npv02.random._sfc64` imported plain `numpy` (uncompressed Cython 3.3 table, see above).
- macOS A: `sys.modules` gained `sklearn.feature_extraction._hashing_fast` (the module-name string in the Mach-O binary is preceded by a data byte `p`, so the regex skipped it). Fixed by renaming exact dotted names of real modules regardless of the preceding byte.
- Linux B: `scv02._lib._test_deprecation_{call,def}` imported plain `scipy`. Their zlib table reads `...__qualname__scipy._lib._test_deprecation_call__set_name__...`, and the length index found for it was wrong. Fixed by applying the exact-module-name rule inside tables without a right-hand boundary.

**Would it have caught the earlier `to_numpy` bug?** Reproduced both forms on Linux, set A:

| variant | import-all | pandas test subset |
|-|-|-|
| v1: old byte patch, `"numpy"` tail left unpatched | **caught**: `init pdsv01._libs.tslibs.timestamps` → `ImportError: bubble imported plain numpy` | caught (with a plain numpy present it loads the wrong numpy: `ValueError: numpy.dtype size changed, may indicate binary incompatibility. Expected 96 from C header, got 88`) |
| v2: tail renamed in place (`to_numpy` → `to_npv01`) | **missed** (1482 modules import fine) | **caught**: `test_nat.py::test_to_numpy_alias` AttributeError, `test_nat_doc_strings[Timestamp.to_npv01]`, `test_overlap_public_nat_methods`, 5 `test_timedelta` failures |

So import-only smoke tests are not enough; a test subset diffed against a baseline is.

## Method C details (`rename_src.py`, `build_src_*.sh`)

- `rename_src.py` rewrites identifier-bounded names in all source/build files (`.py .pyx .pxd .c .h .cpp .src meson.build pyproject.toml ...`) and renames directories. Fixes needed:
  1. numpy: Cython's bundled `Cython/Includes/numpy/math.pxd` must be copied in renamed (`'npv01/math.pxd' not found`).
  2. pandas: `pandas/compat/numpy` is a subpackage addressed as `pandas.compat.numpy` and must not be renamed (`ImportError: C extension: pdsv01.compat.numpy not built`), while `src/vendored/numpy` (C sources) must be (`ERROR: File src/vendored/npv01/datetime/np_datetime.c does not exist`). Rule used: rename dirs that are top-level or not Python packages.
  3. pandas 2.1.4 needs its pinned `meson==1.2.1`, `meson-python==0.13.1`, `cython<3` (newer meson: `Compiler cython cannot compile programs`); numpy 1.26.4 needs Cython 3.0.x on Python 3.12 (0.29.36: `ModuleNotFoundError: No module named 'distutils'`).
- Results: `npv01` 1.26.4 wheel 4.8 MB (22 MB installed) and `pdsv01` 2.1.4 wheel 39 MB (47 MB installed) on mac; arithmetic, linalg, random, fft, pickling (`npv01` in the pickle), `Timestamp.to_numpy`, groupby, describe, to_csv all work with plain numpy/pandas blocked. pandas test subset: 147 failed / 7084 passed, the same 147 timezone failures as the plain wheel (dateutil 4.0 environment). Linux (emulated): both built, smoke OK. The Linux numpy build found no BLAS (`Run-time dependency openblas found: NO`) and used lapack_lite; Colab would need OpenBLAS dev files for parity.
- Builds also need: Cython-version pins per package/version, compilers, BLAS, and for C++/Fortran packages (scipy) gfortran + meson BLAS config. scipy and scikit-learn were not built from source here.

## Timings and disk

| step | macOS arm64 (12 cores) | Linux x86_64, emulated on arm64 (12 cores) |
|-|-|-|
| byte-rename bubble A (old set) | 62–103 s (incl. 265 `codesign` runs), 217–218 MB (261 MB with tests) | 34–47 s, 300 MB (344 MB with tests) |
| byte-rename bubble B (new set) | 87–113 s, 178–180 MB (230 MB with tests) | 70–120 s, 279–280 MB (331–333 MB with tests) |
| ELF reference scan only | n/a | 22–26 s per set |
| validation: import-all | ~2–36 s | ~6 s |
| validation: test subsets (numpy+pandas+sklearn+scipy) | 53–210 s (load-dependent) | 271 s (A), 199–240 s (B) |
| C: rename numpy sdist + build | 1 s + 31 s | 179 s |
| C: rename pandas sdist + build | 40 s (92 s under load) | 144 s |

Ranges are over repeated runs while other jobs were running. Emulation inflates Linux times; native Colab has 2 vCPUs, so builds there would be slower than these 12-core numbers (not measured).

## Recommendation for productizing

1. Use **reference-aware binary renaming** for wheels: ELF via relocations + RIP-relative operands (implemented, x86-64 only), Mach-O via the current regex path (no tail merging seen with ld64). Add aarch64 ELF (ADRP+ADD pairs) before supporting Linux ARM.
2. **Always validate before exposing a bubble**: import-all with the plain-name blocker, plus a per-package test subset diffed against a baseline computed once per (package, version, platform). Refuse the bubble on any new failure, apart from a short allow-list of by-design differences (legacy pickles; libraries that detect numpy by module name).
3. Rename numpy's protocol attributes, including `__array_struct__`, **in every bubble**: no cross-bubble segfaults, and datetime units survive conversion.
4. Ship the pandas **bridge** shims (or an equivalent explicit `davos.convert`) for cross-bubble DataFrames.
5. Keep **method C (source rebuild)** as the fallback for packages whose binaries fail validation, when compilers are available; it removes all binary heuristics but costs minutes and per-package build knowledge.
6. Keep the helper-process approach from `../spike-multiversion` for packages that fail both (torch-like).

Open risks: the `.py` string heuristics (two rules, each found by a failure); the Cython ≥3.1 table heuristic; Mach-O without reference analysis; packages outside this stack were not tested.

## Files

- `shade2.py` (renamer), `elfpatch.py` + `elfrefs.py` (ELF reference analysis and redirect), `lzss_patch.py` (from the previous spike), `elfscan.py` (classification report), `bridge.py` (pandas shims), `validate.py` + `failcmp.py` (validation), `scen_bubble.py` + `run_all.py` + `run_scen.sh` (scenarios), `build_bubbles.sh`, `rename_src.py`, `build_src_*.sh`, probes `probe_*.py`, `survey_bare.py`, `find_index.py`.
- Logs in `logs/` (PNGs from the plot scenarios included).
- Deleted at the end: stores, bubbles, source builds, tool venv, the container `spike-bubble-lx` and the `python:3.12-slim` image pulled for this spike.
