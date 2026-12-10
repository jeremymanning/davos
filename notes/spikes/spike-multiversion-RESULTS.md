# Spike: several versions of one package in one live Python session

Date: 2026-12-09. Throwaway spike, no mocks. Real `uv pip install --target` dirs, real imports, every scenario run in its own subprocess so crashes show up as exit codes.

## Versions used (Python 3.12.11 on macOS arm64; 3.12.12 on Linux aarch64 in Docker)

| set | numpy | pandas | scikit-learn | matplotlib | scipy |
|-|-|-|-|-|-|
| `old` | 1.26.4 | 2.1.4 | 1.3.2 | 3.8.4 | 1.17.1 |
| `mid` | 2.1.3 | 2.2.3 | 1.5.2 | 3.9.4 | 1.18.1 |
| `new` | 2.5.5 | 3.1.2 | 1.9.1 | 3.11.2 | 1.18.1 |
| `torchold` / `torchnew` | torch 2.2.2 + numpy 1.26.4 / torch 2.15.0 + numpy 2.5.5 | | | | |

Each set is one `uv pip install --target store/<set> <pins...>` holding the **full dependency closure** (about 230 MB per set; the torch sets are 360 MB and 643 MB). Shared pure-Python deps (pyparsing, dateutil and so on) are duplicated in each set, which keeps the sets independent. The resolver chose the newest unpinned deps, so the `old` set got pyparsing 3.3, which emits deprecation warnings under matplotlib 3.8.

Scripts: `swaplib.py` (swapper plus optional import router), `a1_scenarios.py`, `run_a1.py` (crash-isolating runner), `mpproxy.py`, `a2_mp.py`, `a2_rpyc.py`, `linux_run*.sh`. Logs: `logs/{mac,mac-route,linux,linux-route}/*.log`.

## Approach 1: side by side in one process (`sys.modules` purge, then a new dir first on `sys.path`)

Swap = stash and delete every module under the set's top-level names from `sys.modules` (the stash keeps them alive), put the new dir first on `sys.path`, then import. The swap plus import took 1.5 to 2.3 s for the full new stack, the same as a cold import.

### Results (macOS; Linux identical unless noted)

| # | scenario / check | outcome |
|-|-|-|
| a1 | import numpy 2.5.5 after 1.26.4 (different dir) | **OK** on both platforms. The numpy 2.x guard is per `.so` file, since Python caches extensions by (path, name). Both `_multiarray_umath` copies and both OpenBLAS copies stay loaded together. |
| a2 | import new full stack after old (and old after new, old→mid→new) | **OK**, no import errors |
| a3 | re-import the **same** numpy 2.x dir after a purge (the earlier failing test) | **FAIL** `ImportError: cannot load module more than once per process`. On Linux, old arrays then also fail (`a.sum()` lazily re-imports `numpy.core._methods`, which raises the same ImportError). |
| a4 | re-import the same numpy **1.26.4** dir without using the cache | Works, with `UserWarning: The NumPy module was reloaded (imported a second time)`. 1.26 has no guard. |
| b1 | old ndarray arithmetic, old `np.linalg.svd`, old LR `predict`/`predict_proba` | **OK** |
| b2 | old DataFrame `describe` / `groupby` / `to_csv` / `to_json` / `repr` after the swap | **FAIL**. Old code's lazy imports now resolve to the NEW modules: `ValueError: object __array__ method not producing an array`, `TypeError: GroupBy.__init__() got an unexpected keyword argument 'axis'`, `AttributeError: 'Index' object has no attribute '_get_values_for_csv'`, `NotImplementedError: 'obj' should be a Series or a DataFrame`, `TypeError: ExtensionArray formatting should use _ExtensionArrayFormatter` |
| b3 | old `fig.savefig`, `ax.plot`, `df.plot()` | **FAIL** `AttributeError: 'Figure' object has no attribute 'items'`, `type object 'Line2D' has no attribute 'items'`, `TypeError: no numeric data to plot`. In the new→old direction: `ModuleNotFoundError: No module named 'numpy._core._methods'` and `'narwhals'` (the old→new sklearn `predict` also breaks in that direction). |
| b4 | numpy alone, old→new on Linux: old `a.sum()` / `np1.linalg.inv` | **FAIL** on Linux: `ModuleNotFoundError: No module named 'numpy.core._methods'` (the lazy import happens later on Linux; on mac it was already loaded) |
| b5 | open file handle, sqlite3 connection | **OK** (stdlib, not affected) |
| b6 | control: the same checks with no swap, both sets | 28/28 OK, so every failure above comes from the swap |
| c1 | new `np.asarray(old_arr)` | **OK, zero-copy** (same data pointer, via buffer / array interface); the result is a new-numpy ndarray |
| c2 | **new ufunc on an old array (`new_np.add(old, old)`)** | **SEGFAULT (exit -11)** on mac and Linux |
| c3 | `old_arr + new_arr`, `new_arr + old_arr` | `TypeError: operand type(s) all returned NotImplemented from __array_ufunc__(<ufunc 'add'>, ...)` |
| c4 | new `pd.DataFrame(old_arr)`; new sklearn `fit(old X)` + predict; old model `predict(new arr)` | **OK** (data converted through `asarray`) |
| c5 | mid (sklearn 1.5.2) `fit(old X)` in the 3-way test | **SEGFAULT (exit -11)**. New 1.9.1 on the same data was OK, so whether it crashes depends on the version. |
| c6 | new `pd.DataFrame(old_df)`, `pd.concat([new_df, old_df])` | `ValueError: object __array__ method not producing an array` |
| c7 | new StandardScaler on an old DataFrame; `clone(old LR)` with new sklearn | `TypeError: expected 0 arguments, got 1`; `RecursionError: maximum recursion depth exceeded` |
| c8 | new matplotlib plotting an old array, savefig | **OK**. The two pyplot registries are separate (`gcf()` is not the old figure). |
| d1 | `isinstance(old_arr, new np.ndarray)`, `isinstance(old_df, new pd.DataFrame)` | `False` (two distinct classes with the same qualified name) |
| d2 | `pickle.dumps(old object)` after the swap | **FAIL** `_pickle.PicklingError: Can't pickle <class 'numpy.ndarray'>: it's not the same object as numpy.ndarray` (same for DataFrame and LogisticRegression). `copy.deepcopy(old_df)` works. |
| e1 | swap back to old using the **cached** module objects | **OK**: same module objects, old arrays/DF/model/fig work again, the new set's objects still usable, swapping forward again reuses the cached new set. **But** state is poisoned: old `df.plot()` still fails (`no numeric data to plot`) because old pandas cached a plotting backend it imported while the new set was active. |
| e2 | 3-way old→mid→new, then back to old and to mid (cached) | Imports OK; the round trip back works; c5 segfault noted above |
| e3 | swap back fresh (no cache) to numpy 1.26 | Works (see a4). Would FAIL for numpy ≥2 (a3). |
| f1 | two OpenMP runtimes (old + new sklearn `libomp.dylib` / `libgomp-*.so`): HistGradientBoosting fit old→new→old, KMeans | **OK**, no `OMP: Error #15`, no OpenBLAS warnings. threadpoolctl reports both libomp copies (only a light workload was tested). |
| f2 | **torch 2.2.2, then torch 2.15.0** in one process | **ABORT (SIGABRT, exit 134)** on mac at `from torch._C import *` (`torch/__init__.py:505`) with no message: `Fatal Python error: Aborted`. Linux: no abort, but `SystemError: <garbage>() method: bad call flags` (the pybind11/C-API type tables clash), then `Bus error` (exit -11) at interpreter exit. |

### Optional "import router" (`ROUTE=1`, `swaplib.enable_router`)

This overrides `builtins.__import__` and `importlib.import_module`. When the calling frame's `__file__` is inside an inactive set, `sys.modules`/`sys.path` temporarily show that set. Results:
- old→new: 25 OK / 15 FAIL, up from 20/20. `describe`, `to_csv`, `to_json`, `clone` and `to_dict` become OK.
- **The cached swap back is fully clean** (old `df.plot()` works again; no poisoning).
- It still fails wherever C or Cython code imports through `PyImport_Import`. That function looks the module up in `sys.modules` *after* `__import__` returns, and the router has already restored the active set's view: `KeyError: 'numpy.core._dtype'` (from `pandas._libs.lib.infer_dtype`) and `KeyError: 'numpy.core._methods'` (old `savefig`).
- Cross-version ufunc segfaults are unaffected.

## Approach 2: helper process on the new set, main process stays on the old set

Main: numpy 1.26.4 / pandas 2.1.4 with live state (arrays, DF, fitted LR, Agg figure, open file, sqlite). Worker: the same interpreter with `PYTHONPATH=store/new`.

| check | rpyc 6 classic | minimal stdlib proxy (`mpproxy.py`: only raw buffers + stdlib types cross the wire) |
|-|-|-|
| worker startup | 108 ms incl. remote numpy import | 69–93 ms spawn+connect; worker stack import 0.75–1.0 s |
| new `np.linalg.svd(main arr)` → main arr | OK (needs explicit `deliver`/`obtain`) | OK, the result is a main-process `np.ndarray` |
| remote `np.sum(local arr)` passed as a netref | FAIL `cannot dump <member '____id_pack__' of 'BaseNetref' objects>` | n/a |
| fit new sklearn in the worker, predict from main | OK (94) | OK (94); the model stays in the worker as a Handle |
| main live state after all calls | untouched | untouched (fig/file/sqlite OK) |
| `isinstance(remote obj, local class)` | **True** for netref ndarray (netref fakes `__class__`); `netref + local arr` → `TypeError ... NotImplemented from __array_ufunc__` | False (Handle); repr `<remote sklearn...LogisticRegression: LogisticRegression()>` |
| pandas 3.1 DF → pandas 2.1 (pickle) | FAIL `TypeError: StringDtype.__init__() takes from 1 to 2 positional arguments but 3 were given` | avoided by design (arrays/columns only) |
| pandas 2.1 DF → pandas 3.1 | OK | OK via `to_numpy()` |
| numpy 2.5 pickle → 1.26, 1.26 → 2.5 | both OK | n/a (no pickled numpy) |
| sklearn 1.9 model pickled → 1.3 | loads with `InconsistentVersionWarning` | n/a |
| plotting in the worker → PNG bytes to main | OK, about 29 ms per plot (mac), 35 ms (Linux) | OK, about 29 ms per plot (mac), 74 ms (Linux) |
| small call latency | `rnp.add(1,2)` **1.3 ms**; attribute 70 µs; deliver+sum+obtain of 10 floats 3.4 ms; predict(10×3) 3.5 ms | no-op 43–97 µs; `np.sum`(10 floats) 50 µs; predict(10×3) 136 µs |
| 100 MB array | deliver **4.4 s**, obtain **4.5 s** (local pickle round trip baseline 0.03 s) | raw bytes echo 0.10–0.13 s; one way 0.045 s; round trip 0.125 s; shm with a copy in 0.023–0.03 s; shm both ways 0.053–0.058 s; **pre-allocated shared buffer 0.003 s (zero-copy, in-place writes visible to main)** |

Gotcha: on Python <3.13, `SharedMemory(name=...)` attach registers the segment with the attaching process's resource tracker, which unlinks it at exit. The worker has to call `resource_tracker.unregister` (the `track=False` parameter only exists from 3.13).

## Platforms

- macOS 27.2 arm64, Python 3.12.11: everything above.
- Linux aarch64 (Docker `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`, Debian bookworm, glibc): approach-1 matrix run. The results match macOS, including the same segfaults (c2, c5), apart from b4 and a3 (lazy `numpy.core._methods` failures show up earlier on Linux). Linux-only results:
  - OpenMP: two `libgomp-*.so` copies coexist, with HGB fits old→new→old OK. Two OpenBLAS copies (old `libopenblas64_p` + new `libscipy_openblas64_`) are both loaded, with no warnings.
  - torch 2.2.2 → 2.15.0: `SystemError: ...() method: bad call flags`, then `Bus error` at exit.
  - Proxy (mpproxy): no-op 22–25 µs, np.sum(10) 28 µs, predict(10×3) 114–120 µs, 100 MB raw-bytes echo 0.12–0.16 s, pre-shared buffer 0.0026 s, shm copy-in 0.05 s, shm both ways 0.097 s.
  - **Shared memory gotcha:** with Docker's default 64 MB `/dev/shm`, a 100 MB `SharedMemory` segment can be created, but writing to it kills the process with `Bus error` (SIGBUS). It works with `--shm-size=1g`. Colab's `/dev/shm` size is unverified; fall back to socket bytes when a segment does not fit.
  - rpyc in the container: small calls were about **40 ms** (`rnp.add(1,2)` 40.4 ms, predict 50.9 ms; likely Nagle/delayed-ACK on its socket), and 100 MB took 7.0–7.1 s each way.
- **Untested:** Linux x86_64 (Colab's architecture), Windows, Python other than 3.12, GPU/CUDA torch, conda-built packages, real Jupyter/IPython kernels (plain scripts were used; kernel-specific behaviour such as IPython's display formatter caching type objects was not exercised).

## Recommendation

- **In-process side by side is not safe as a general feature.**
  - Importing works, and so does keeping old objects in a narrow sense (raw ndarray arithmetic, sklearn predict).
  - Rich old objects (DataFrame, figures) break as soon as their code lazily imports anything after a swap, and cached swap-backs can stay poisoned.
  - Mixing objects across versions in ufuncs segfaults the kernel. torch aborts on the second import. Pickling old objects fails.
  - An import router fixes the pure-Python lazy imports but cannot fix the C-level `PyImport_Import` ones.
  - At most, it is acceptable for a carefully scoped mode: "switch, and treat objects from the previous version as frozen, converting arrays with `np.asarray`". Swap-back must always reuse cached modules (numpy ≥2 cannot be re-imported from the same dir).
- **The helper-process approach is the robust option.**
  - Main-process state is never touched.
  - Each version runs in its own interpreter with no ABI interaction. That includes torch, which cannot be loaded twice in one process.
  - Costs: about 0.1 s worker spawn plus the package import, about 50–140 µs per call with a lean stdlib protocol, and about 0.1 s per 100 MB over a socket. Shared memory gets that to about 0.003 s.
  - Use a custom minimal protocol (raw buffers + handles), not pickled library objects (pandas 3→2 pickle fails) and not rpyc netrefs. rpyc was about 30× slower per call and about 40× slower for bulk data, and it gives misleading `isinstance` results.
  - Objects that cannot be transferred stay in the worker as handles. Plots come back as PNG bytes.
