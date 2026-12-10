# Spike: renamed ("shaded") copies of numpy 1.26.4 and numpy 2.x in ONE process

Date: 2026-12-09. Throwaway spike. Real installs, real imports, no mocks. Each scenario ran in its own subprocess so a segfault shows up as an exit code (`rc=-11`).

Goal under test:
```python
np1 = smuggle numpy   # pip: numpy==1.26.4
np2 = smuggle numpy   # pip: numpy==2.x
x = np1.arange(5).sum(); y = np2.linspace(0, 1, 5)
```
Both are real module objects (no proxies), each under its own top-level name, with pandas, sklearn and matplotlib built against each one.

## TL;DR

- **The renaming works on macOS arm64 and Linux x86_64.** Every `numpy` module-name reference in `.py` files and in compiled `.so` files is rewritten to a same-length name (`npv01` / `npv02`), and the macOS binaries are re-signed ad hoc.
  - numpy 1.26.4 and 2.5.5 then import together in one process with nothing named `numpy` in `sys.modules`.
  - Arithmetic, ufuncs, random, BLAS linalg, fft, strings, datetimes, masked arrays, threads and pickling each work within either copy.
  - On macOS, full renamed stacks also import and run side by side: pandas 2.1.4 / 3.1.2, scikit-learn 1.3.2 / 1.10.0, scipy 1.13.1 / 1.18.1 and matplotlib 3.8.4 / 3.11.2.
- **The hard part was compiled string tables, not CPython.** CPython only uses the last component of `spec.name` to find `PyInit_*`, so renaming the top-level package is fine.
  - Cython ≥ 3.1 compresses every string constant of a module into one LZSS or zlib blob, so the names are not visible to a byte search.
  - GNU ld on Linux tail-merges strings, so `"numpy"` shares its bytes with `"to_numpy"`.
  - I wrote an exact-size LZSS re-encoder and a zlib re-encoder (with a zopfli fallback). Those fix the first problem. The second one is **still open for pandas on Linux** (details below).
- **Cross-copy mixing**
  - **Plain renaming:** explicit conversion works and is zero-copy (`np2.asarray(a1)`, `np2.from_dlpack(a1)`).
    - Operators between copies raise `TypeError`, which is safe.
    - **A ufunc called on only foreign arrays segfaults** (`np2.add(a1, a1)`, `np2.sqrt(a1)`), which is not safe.
  - **Also renaming numpy's dispatch-protocol attributes in one copy** (`__array_ufunc__`, `__array_function__`, `__array_wrap__`, `__array_priority__`, `__array_prepare__`) gave **every mixing operation I tested working with no segfaults** on both platforms. That covers `a1 + a2`, `np2.add(a1, a1)`, `np2.concatenate([a1, a2])`, `a2[a1 > 2]`, and sklearn-2 fitting numpy-1 data.
  - That protocol rename is an untested design idea beyond these checks.
- **Things that remain broken or dangerous:**
  - **datetime64 silently loses its unit** across copies.
  - pandas objects cannot be passed across copies (`ValueError: object __array__ method not producing an array`).
  - `np2.dtype(a1.dtype)` raises `TypeError`.
  - One false-positive rename (`config["plotting"]["matplotlib"]`) breaks `DataFrame.plot`.
  - pandas on Linux is blocked by tail-merged strings.

## Platforms and versions

| | macOS (this machine) | Linux |
|-|-|-|
| OS / arch | macOS 27.2, arm64 | Docker `python:3.12-slim` `--platform linux/amd64` (x86_64 emulated on arm64; same arch as Colab) |
| Python | 3.12.11 (uv) | 3.12 (image) |
| set A | numpy 1.26.4, pandas 2.1.4, scikit-learn 1.3.2, scipy 1.13.1, matplotlib 3.8.4, contourpy 1.3.3, joblib 1.6.0 | same pins (Linux wheels) |
| set B | numpy 2.5.5, pandas 3.1.2, scikit-learn 1.10.0, scipy 1.18.1, matplotlib 3.11.2, contourpy 1.4.0, narwhals 2.31.0 | same |

Not tested: Windows, Python other than 3.12, conda builds, GPU builds, Jupyter kernels (plain scripts only), torch (see the assessment below).

## How the shading works (`shade.py`, `lzss_patch.py`)

Usage: `python shade.py SRC OUT numpy=npv01 pandas=pdsv01 ... [--attr __array_ufunc__=__arr_ufunc01__ ...]`. Every package in the mapping is copied to `OUT/<newname>` (`tests/` dirs dropped) and rewritten with the full mapping:

1. **`.py` files.** Each mapped name is replaced when it is not preceded by a word character or `.`, in both code and strings. That covers `import numpy`, `from numpy.x import`, `"numpy._core.multiarray"` and `set_module('numpy')`.
   - In `from X import a, b`, only `X` is renamed. scipy ships a *subpackage* called `array_api_compat.numpy`, and renaming the imported names broke it with `ImportError: cannot import name 'npv02' from 'scv02._external.array_api_compat'`.
2. **Compiled files, plain strings.** A byte regex replaces the identifier-bounded name. It also handles Cython's length-prefixed mangling: `__pyx_t_5numpy_int32_t` must be renamed, or Cython's C-API signature check fails with `TypeError: C function npv02.random._common.check_constraint[double] has wrong signature (expected ...5numpy..., got ...5npv02...)`. The replacement must be the **same length**.
   - A different-length name was not attempted: C strings are referenced by address and can be tail-shared, and Cython stores explicit lengths.
3. **Cython ≥ 3.1 compressed string tables.**
   - In Cython 3.3 the default is in-house LZSS (`Cython/Compiler/Code.py`: `(90, 'lzss', lzss_compress),  # default compression`). The decoder in `Cython/Utility/StringTools.c` rejects any compressed length other than the one compiled in: `if (unlikely(src_length != compressed_length)) goto decompression_failed;` → `RuntimeError: LZSS string data decompression failed`.
   - numpy 2.5.5's random modules (Cython 3.3.1) and pandas 3.1.2 (Cython 3.3.2) use LZSS. scipy 1.18.1 and scikit-learn 1.10.0 (Cython 3.2.9) use zlib.
   - `lzss_patch.py` handles both:
     - **Find the blob.** I brute-force scan for stream starts, then check each candidate three ways:
       - Cython's own `lzss_compress` must reproduce the bytes exactly.
       - The decompressed length, or that length minus 1, must appear as an immediate in the machine code. I read these from arm64 MOVZ/MOVK and x86 `mov imm32`. On arm64, `mov w25,#0x6985; movk w25,#0x2,lsl#16; add x1,x25,#1` gives `PyBytes_FromStringAndSize(NULL, 158086)`.
       - Prefer an end where Cython's `str_length_index` array (a u32 array) sums exactly to that length.
       - The immediate check is needed because many *prefixes* of a stream also re-compress bit-exactly. Picking a prefix that is too short misaligns the flag groups, and the module then fails with the LZSS error.
     - **Rename.** Split the table into strings using the length index when it can be found and passes a sanity check. Otherwise fall back to a heuristic: the table has no separators (`...isenablednumpy._core.multiarray...`), and identifiers that merely contain the name (`to_numpy`) are protected.
     - **Re-encode to the exact original length.** I re-compress, then nudge the token stream (peel literals off references, or merge runs of literals into references) until the byte length is exact. The result is verified by decoding.
     - **zlib.** `zlib.decompress` ignores trailing bytes, so the new stream only needs to be ≤ the old length; it is padded with NULs. Where zlib at level 9 came out larger, zopfli fit.
4. **macOS:** `codesign -f -s -` on every modified binary.
   - **Linux:** auditwheel's `numpy.libs/` dir is referenced through RPATH `$ORIGIN/../../numpy.libs`, which the byte patch also renames, so the dir has to be copied as `npv01.libs`. The first run failed with `ImportError: libopenblas64_p-r0-0cf96a72.3.23.dev.so: cannot open shared object file`.
5. **Bundled shared libraries** (OpenBLAS, libgfortran, libomp/libgomp) are copied unchanged. Two copies at different paths loaded and worked together; the earlier spike showed the same.

**Time and size** to produce a renamed copy (unoptimised Python; most of the time is the protected-identifier scan):

| what | macOS arm64 | Linux x86_64 (emulated) |
|-|-|-|
| numpy 1.26.4 alone (151 .py, 23 .so) | 1.1 s | n/a |
| numpy 2.5.5 alone (8 LZSS tables) | 2.2–2.7 s | n/a |
| full set A (numpy+pandas+sklearn+scipy+mpl) | 48 s | 60 s |
| full set B | 67 s | 103 s |

The renamed copy is about the same size as the install (set A 219 MB, set B 178 MB), so it needs disk equal to one extra install.

## Results: numpy only (`scen_numpy.py`)

| scenario | macOS | Linux x86_64 | detail |
|-|-|-|-|
| import both, no `numpy` in `sys.modules` | OK | OK | `1.26.4 …/npv01/__init__.py`, `2.5.5 …/npv02/__init__.py` |
| basic ops, ufuncs, strings, datetime, masked | OK | OK | |
| random (Generator, RandomState), linalg inv/svd/eigvalsh, 400×400 matmul (BLAS), fft | OK | OK | `svd [13.2418 13.1244 12.3560]` identical in both copies |
| `np2.asarray(a1)` / `np1.asarray(a2)` | OK, zero-copy | OK | writes through `b` are visible in `a1` |
| `np2.add(a1, a1)`, `np1.add(a2, a2)` | **SEGFAULT rc=-11** | **SEGFAULT rc=-11** | |
| `a1 + a2` | TypeError | TypeError | `operand type(s) all returned NotImplemented from __array_ufunc__(<ufunc 'add'>...)` |
| `np2.sum(a1)` | OK (returns `npv01.float64`) | OK | |
| `np2.concatenate([a1, a2])` | TypeError | TypeError | `no implementation found for 'npv02.concatenate' on types that implement __array_function__: [<class 'npv01.ndarray'>, <class 'npv02.ndarray'>]` |
| `isinstance(a1, np2.ndarray)` | False | False | |
| `np2.dtype(a1.dtype)` | TypeError | TypeError | `Cannot interpret 'dtype('float64')' as a data type`; `np2.dtype(a1.dtype.str)` works |
| pickle round trip in each copy (ndarray, scalar, dtype, Generator, MaskedArray) | OK | OK | pickles reference `npv01.*` / `npv02.*` |
| load an npv01 pickle into npv02 / into real numpy 2.5.5 | OK | not run | `Unpickler.find_class` remapping `npv01`→`npv02` / `numpy`, or rewriting module names in a protocol-0 stream |
| 4 threads (2 per copy) doing rng + matmul, then gc | OK | OK | |
| both renamed copies plus an un-renamed `numpy` (3 copies) | OK | not run | `2.5.5 1.26.4 2.5.5` |

## Results: cross-copy interop (`scen_interop.py`, full stacks)

Columns:
- **plain**: renamed module names only.
- **+proto**: set A additionally renames numpy's dispatch protocol attributes (`--attr __array_ufunc__=__arr_ufunc01__ __array_function__=__arr_function01__ __array_wrap__=__arr_wrap01__ __array_priority__=__arr_priority01__ __array_prepare__=__arr_prepare01__`), applied consistently across all of set A's code and binaries.

| operation | plain mac | plain Linux | +proto mac | +proto Linux |
|-|-|-|-|-|
| `np2.add(a1,a1)` | **rc=-11** | **rc=-11** | OK → `npv02.ndarray` | OK |
| `np1.add(a2,a2)` | **rc=-11** | **rc=-11** | OK | OK |
| `np2.sqrt(a1)` | **rc=-11** | **rc=-11** | OK | OK |
| `np2.add(a1,a2)`, `a1+a2`, `a2+a1`, `a1==a2`, `a2<a1`, `a1@a2.T` | TypeError (NotImplemented) | same | OK (result type follows the left operand / the ufunc's copy) | OK |
| `np2.concatenate([a1,a2])`, `np2.dot(a1,a2.T)`, `np2.stack`, `np2.copyto(a2,a1)` | TypeError (`no implementation found ... __array_function__`) | same | OK | OK |
| `np2.sum(a1)`, `np2.mean(a1)`, `np2.where(a1>2,a1,0)`, `np2.array([a1,a2])`, `np2.concatenate([a1,a1])`, `a2[i1]`, `a1[i2]`, `a2[a1>2]`, `a2[0]=a1[0]` | OK | OK | OK | OK |
| `np2.from_dlpack(a1)`, `np1.from_dlpack(a2)` (incl. strided, int8) | OK, zero-copy | OK | OK | OK |
| conversion `np2.asarray(a1)` for float/int/bool/complex/structured/`<U`/`S`/object/strided/F-order/0-d/`>f8`/float16 | OK, zero-copy, values equal | OK | OK | OK |
| datetime64[D], timedelta64[s] via `asarray` | **unit silently dropped**: `datetime64[D]` → generic `datetime64`; repr then fails with `ValueError: Cannot convert a NumPy datetime value other than NaT with generic units`. `__array_interface__` typestr is `<M8[D]`, but the result is unit-less. `from_dlpack` raises `BufferError: DLPack only supports signed/unsigned integers, float and complex dtypes`. Workaround: `np2.asarray(a.view('i8')).view(a.dtype.str)` | same (log) | same | same |
| StringDType (numpy-2-only) → npv01 | TypeError `data type '<T16' not understood` | | | |
| `np2.ma.asarray(np1 masked)` | TypeError `Cannot change data-type for array of references.` (rebuild from `.data` + mask works) | | | |
| `np2.datetime64(np1.datetime64(...))` | ValueError `Could not convert object to NumPy datetime` | | | |
| pandas B on numpy-1 arrays: `DataFrame(a1)`, describe, groupby, to_csv | OK (data becomes `npv02`) | **import FAIL** (see Linux below) | OK | import FAIL |
| pandas A on numpy-2 arrays | OK | import FAIL | OK | import FAIL |
| `pd2.DataFrame(df1)`, `pd2.concat([df2, df1])` | ValueError `object __array__ method not producing an array` | | same | |
| `df2.x + df1.x` | TypeError (NotImplemented) | | **OK** | |
| `pd2.api.interchange.from_dataframe(df1)`, `pd2.DataFrame(df1.to_dict('list'))` | OK | | OK | |
| `np2.add(Series1, 1)` (Series from the other copy) | n/a | | ValueError `object __array__ method not producing an array` | |
| sklearn B `fit` on numpy-1 X | FAIL `TypeError: no implementation found for 'npv02.may_share_memory' ... [npv02.ndarray, npv01.ndarray]` (in `check_array`) | same | **OK** | OK |
| sklearn A `fit` on numpy-2 X | OK (score 0.99) | OK | OK | harness bug (forgot to copy `scikit_learn.libs`: `libgomp-a34b3233.so.1.0.0: cannot open shared object file`) |
| sklearn A + B side by side: KMeans, HistGradientBoosting (two OpenMP runtimes), scipy.linalg.det in each | OK (KMeans inertia 1409.43 in both, HGB 1.0) | OK | OK | harness bug, as above |
| matplotlib A and B each savefig (Agg); one figure plotting a1 and a2 | OK (PNG checked by eye: both lines correct) | OK | OK | OK |
| `DataFrame.plot()` | FAIL `KeyError: 'matplotv02'` (false-positive rename of the *string* `config["plotting"]["matplotlib"]`; the option was registered under the unrenamed dotted key `"plotting.matplotlib.register_converters"`) | FAIL | FAIL | FAIL |

Within one copy, the protocol rename keeps dispatch intact: `np1.add(pd1.Series)` still returns a `pdsv01` `Series`.

### Why the plain ufunc call segfaults, and why +proto avoids it (reasoning from the observed behaviour; I did not get a debugger backtrace, because lldb hung here)

- `np2.add(a1, a1)` sees that `a1` has an `__array_ufunc__` which is not `npv02.ndarray.__array_ufunc__`, so it calls it. That is npv01's C implementation, which receives an npv02 ufunc object and treats it as its own `PyUFuncObject` struct. The layouts differ between 1.26 and 2.x, so it crashes.
- When both copies are involved (`np2.add(a1, a2)`), each side returns NotImplemented, giving a TypeError instead.
- With the protocol attributes renamed in one copy, neither copy recognises the other's arrays as protocol participants. Each then treats a foreign array as a generic object exposing `__array_interface__` and the buffer protocol, and converts it.
- **One shared ndarray type for both copies is not feasible.** Each copy's ndarray, dtype and ufunc are C structs whose layouts changed in 2.0, and every C function checks `PyArray_Check` against its *own* type object. That is why `np2.dtype(a1.dtype)` and `pd2.DataFrame(df1)` (`__array__` must return *its own* ndarray: `object __array__ method not producing an array`) fail. Making the checks accept the other type would let C code read foreign structs with the wrong layout, which is the segfault above.
- **`ndarray` attributes cannot be patched from Python either.** I did not test this here; it follows from ndarray being a static C type.

## Linux-specific blocker: string tail merging (pandas)

Pandas imports on macOS but not on Linux x86_64: `pdsv01._libs.tslibs.timestamps`: `ModuleNotFoundError: No module named 'numpy'` (both pandas 2.1.4 and 3.1.2).

- After patching, the only `numpy` bytes left in `timestamps.so` were inside `"to_numpy\0"` and `"_Timestamp.to_numpy\0"`.
- Patching `\0to_numpy\0` → `\0to_npv01\0` as well makes `import pdsv01` succeed, but `Timestamp.to_numpy` then disappears and `to_npv01` appears (`probes/linux_probe6.sh`: `has to_numpy: False has to_npv01: True`).
- So the linker placed `"numpy"` as the tail of `"to_numpy"`, and the two strings share bytes. In-place byte patching cannot rename one without the other. A fix needs either of:
  - (a) rewriting the code references (RIP-relative `lea`) to point at a new string, which means disassembly and relocations;
  - (b) a scoped import alias: while `pdsv01`'s extension modules initialise, resolve `"numpy"` to `npv01`.
- **Neither fix was tried.** macOS ld64 did not tail-merge these strings.

## Can davos automate this generically?

- **Pure-Python packages: yes, cheaply and reliably.** This is what pip's `vendoring` and `python-vendorize` already do (see research). The residual risk is false-positive string renames such as the `config["plotting"]["matplotlib"]` case; plugin or entry-point lookups that go by distribution name are also expected to break (inference). `importlib.metadata` is not carried over, because `dist-info` is not copied.
- **C or Cython extensions: possible, but it is binary surgery with several format-specific traps found in this spike.** Each one silently produced a module that fails at import with a misleading error:
  - the same-length name constraint;
  - Cython mangled names (`5numpy_`);
  - LZSS tables with exact-length checks, and zlib tables;
  - separator-less tables that need `str_length_index` or heuristics;
  - code-immediate discovery per architecture (arm64 and x86-64 are implemented; Windows/PE is not);
  - Mach-O re-signing;
  - auditwheel `.libs` RPATH renames;
  - GNU-ld tail merging (unsolved).
  - Every new Cython or compiler release can add another trap. Reasonable gates for davos: after shading, import every extension module of the renamed copy in a subprocess, and refuse on any failure.
- **Bundled shared libraries:**
  - Two OpenBLAS copies (mac `libopenblas64_` and Accelerate; Linux `libopenblas64_p` and `libscipy_openblas64_`) and two OpenMP runtimes (libomp/libgomp: HGB and KMeans in both sklearn copies) worked together.
  - matplotlib and contourpy pybind11 modules in both copies did not clash.
  - Not tested: CUDA, MKL with Intel OpenMP plus libgomp in one process, and anything that registers process-global state (signal handlers, atexit, a global C++ type registry).
- **Packages to refuse (and fall back to a helper process).** From the previous spike, two torch copies abort (`SIGABRT`) on macOS, and Linux reported `SystemError: ... bad call flags` followed by a `Bus error`. Candidate detection rules, none of them implemented here:
  - a single huge non-Python shared library (`libtorch*`, `libtensorflow*`, `libjax*`, CUDA libs);
  - extensions that export `PyInit_` names whose last component collides with another copy *and* use single-phase init with globals;
  - pybind11 or nanobind modules that are not `module_local` (I did not determine how to detect this statically);
  - Cython string tables the patcher could not find or verify (`patch_exact` reported none, as for `_bounded_integers` on Linux, or fell back to the heuristic);
  - any import failure in the post-shade smoke test.
- **Mixing:** with plain renaming, davos must warn that passing one copy's arrays to the other copy's ufuncs **crashes the kernel**.
  - The protocol-attribute rename in one copy removed every crash and made implicit mixing work in all tested cases.
  - It changes numpy's public protocol names inside that copy, so third-party array libraries outside the shaded set (xarray, dask, pint, cupy) would no longer dispatch with it unless they are shaded too. That is an inference, not tested.
  - datetime64 interop loses units and must be special-cased.

## Recommendation

- **As a general davos feature, renaming is not ready.** It is feasible for numpy itself on both platforms and for full scientific stacks on macOS. But it depends on reverse-engineering Cython's private string-table formats and linker behaviour; it is fragile across Cython and compiler versions; and it is still broken for pandas on Linux, i.e. Colab.
- **If pursued:**
  1. Scope it to an allow-list of tested packages and versions.
  2. Always run a post-shade import smoke test in a subprocess.
  3. Default to protocol-attribute renaming in the older copy, so cross-copy ufunc calls cannot segfault.
  4. Special-case datetime64 conversion.
  5. Refuse torch-like packages.
  6. Solve the Linux tail-merge problem first (the scoped import alias is the cheapest idea to try).
- **A build-from-source route would be more robust for C extensions.** That means renaming the sdist and building it with `CYTHON_COMPRESS_STRINGS=0` (and `-fno-merge-constants` for gcc to avoid tail merging; that flag was not tested). It needs compilers and takes minutes per package, which may not fit Colab.
- **Otherwise the helper-process approach from the previous spike** (`../spike-multiversion/RESULTS.md`) remains the only option that works for arbitrary packages, including torch.

## Research on existing approaches (citations in `research_notes.md`)

- **pip `vendoring`** (https://github.com/pradyunsg/vendoring): regex import rewriting of `.py` files only ("simplify vendoring pure Python dependencies"). `.so` files are never touched.
- **`python-vendorize`** (https://github.com/mwilliamson/python-vendorize): AST rewrite to relative imports, "pure-Python dependencies" only.
- **mitsuhiko `multiversion`** (https://github.com/mitsuhiko/multiversion): Python 2 `__import__` hook loading `name-version/` dirs as `multiversion.space.<pkg>___<hexver>`; dead since 2011. Armin's 2024 essay (https://lucumr.pocoo.org/2024/9/9/multiversion-python/) says of native modules "The only workaround I know right now would be to perform stack walking."
- **`pluginbase`** (hidden `_internalspace._sp<md5>` namespace) and **`localimport`** (restores `sys.modules`; archived): neither renames C extensions.
- **nixpkgs-pytools `python-rewrite-imports`** (https://github.com/nix-community/nixpkgs-pytools): hashed renames via rope; its author called C extensions "a little harder".
- **setuptools multi-version eggs** (https://setuptools.pypa.io/en/latest/deprecated/pkg_resources.html): deprecated; "this functionality is not supported by Python itself".
- **No tool I found rewrites Python module names inside a `.so`.** The closest C-level analogs rename *shared libraries*:
  - auditwheel (`copylib`: "Rename the shared object from soname to soname.<unique>", plus `replace_needed`);
  - delocate (`_make_install_name_ids_unique`);
  - numpy/scipy's OpenBLAS built with `SYMBOLPREFIX=scipy_`.
- **CPython 3.12** (https://github.com/python/cpython/blob/3.12/Python/importdl.c): the init symbol uses "the short name (substring after last dot)", so renaming the top-level package keeps `PyInit__multiarray_umath`. Single-phase modules get their full name through the package-context substitution (`import.c` `_PyImport_ResolveNameWithPackageContext`), and the extension cache key is (filename, name).
- **numpy 2.4+** has `static int module_loaded` with "cannot load module more than once per process", and declares `Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED`. Both are per loaded image, so a copied `.so` loads fine, as observed. numpy's C code hard-codes `"numpy._core._exceptions"`, `"numpy.exceptions"` and others, and its `import_array` (`"numpy._core._multiarray_umath"`) is compiled into every downstream extension. That is why every scipy, sklearn and pandas `.so` needs patching too.
- **Other ecosystems:**
  - Node resolves `require` relative to the requiring file (nested node_modules).
  - Maven Shade rewrites bytecode ("rewritting the affected bytecode").
  - OSGi gives each bundle its own class loader.
  - Cargo links several semver-incompatible versions using symbol-mangling disambiguators, but allows "at most one package per links value" for native libraries.
  - Julia loads one version per session (Discourse posts; the exact wording is unverified).
  - Python has no built-in equivalent: `sys.modules` is one flat, name-keyed cache.
- **discuss.python.org threads from 2019, 2020 and 2025** were all negative: isinstance breakage, "tons of bugs", and the old multi-version installs were dropped as unmanageable.

## Files

- `shade.py`: the renamer. `lzss_patch.py`: Cython LZSS/zlib string-table patching.
- `scen_numpy.py`, `scen_interop.py`: scenarios. `run_all.py`: subprocess runner. `run_interop.sh`, `shade_sets.sh`: mac drivers. `linux_run.sh`: the Docker Linux driver.
- `probes/linux_probe*.sh`: the Linux tail-merge investigation.
- `research_notes.md`: research with URLs and quotes.
- `logs/mac*`, `logs/linux*`: per-scenario logs and the PNGs written by each run.
- Large installs (`store/`, `shaded*/`, `.venv`) were deleted at the end.
