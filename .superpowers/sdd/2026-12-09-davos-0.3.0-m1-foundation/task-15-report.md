# Task 15 report: Final M1 verification (2026-12-10, HEAD 8333725)

STATUS: BLOCKED at Step 2 (stubtest). Steps 1, 3, 4 and mypy/pylint pass.

## Step 1: full suite
Pre-step: pip install -r tests/kernel-requirements.txt (quiet), pip freeze captured (64 lines) before and after.
`.venv/bin/pytest tests/ -v -rs`:
```
=========================== short test summary info ============================
SKIPPED [1] tests/conftest.py:202: runs when IPYTHON_VERSION != 'latest'
SKIPPED [3] tests/conftest.py:219: Test requires Google Colab
================== 484 passed, 4 skipped in 338.54s (0:05:38) ==================
```
Freeze diff before/after: EMPTY (diff exit 0).
Skips (4): 
- tests/test__environment_and_init.ipynb::test_expected_ipython_version, "runs when IPYTHON_VERSION != 'latest'" (tests/conftest.py:202). NOTE: this is a version-matrix skip, not a missing tool or Colab, so it does not match the brief's wording "every skip names a missing tool or Colab". Env var IPYTHON_VERSION is unset in this run.
- 3x "Test requires Google Colab" (test_auto_rerun_disabled_colab, test_ipython_shell_is_colab_shell, test_noninteractive_mode_disabled_colab).
conda 26.9.4 and mamba 2.9.0 present, so no conda/mamba skips.

## Step 2: types and lint
`mypy davos/`: Success: no issues found in 27 source files (mypy 2.4.1 (compiled: yes))
`pylint davos/`: exit 0, Your code has been rated at 10.00/10 (previous run: 10.00/10, +0.00)
stubtest, brief's exact command: FAILS before checking anything:
```
error: not checking stubs due to failed mypy compile:
davos/core/installers/base.pyi: error: Duplicate module named "davos.core.installers.base" (also at "/Users/jmanning/davos/davos/core/installers/base.pyi")
```
Cause: the package `davos.core.installers` is walked by stubtest, and its submodules are also listed explicitly. Dropping the explicitly-listed submodules (davos.core.installers.base/pip/uv/conda/specs; stubtest still checks them as part of the package) gives a real run:
`DAVOS_HOME=$(mktemp -d) .venv/bin/python -m mypy.stubtest davos.core.onion davos.core.transform davos.core.process davos.core.installers davos.core.project davos.core.consent davos.core.engine davos.core.loaders` -> "Found 28 errors (checked 13 modules)". Full output: /private/tmp/claude-501/s/077417489320/scratchpad/stubtest.out (scratchpad). Categories:
1. 13 pairs of `<module>.__all__ ... do not correspond to the names exported at runtime` / `__all__ is inconsistent, runtime is not a type` for onion, transform, process, installers, installers.base/conda/pip/specs/uv, project, consent, engine, loaders. Stub `__all__` is seen as "Type alias for list[Literal[...]]" with an empty "exported in the stub" side, e.g. "Names exported at runtime but not in the stub: ['transform_lines']" while the stub declares it. Looks like a stub/mypy-version idiom problem (how `__all__` is written in the .pyi), not a runtime defect.
2. `davos.core.onion.InstallerName is not a Union`: stub declares `Literal['pip'] | Literal['uv'] | Literal['conda'] | Literal['mamba']`; runtime is a typing construct (`def (*args, **kwargs)`), i.e. a NewType-like or alias mismatch.
3. A REAL signature mismatch: `davos.core.project.get_project is inconsistent, stub parameter "name" differs from runtime parameter "project_name"` (stub davos/core/project.pyi:115, runtime davos/core/project.py:1537 `def (project_name, create=False)`).
Not fixed (no code changes in this task).

## Step 3: smoke (interpreters: ~/.local/bin/python3.11 = 3.11.18, ~/.local/bin/python3.13 = 3.13.18; scratch dirs smoke-<v>-1796906705 under the scratchpad, DAVOS_HOME=<dir>/home)
Both versions printed (tail):
```
Successfully installed tabulate-0.9.0
0.9.0 -  -
1  2
-  -
None
```
3.11: PASS. 3.13: PASS. The final `None` (find_spec) shows the venv itself was not modified.

## Step 4: IPython 9 session (3.13 venv, IPython 9.19.1, DAVOS_HOME=<dir>/home2)
Output contained "Successfully installed tabulate-0.9.0" and "In [3]: 0.9.0", no traceback. Only a RuntimeWarning "davos does not officially support IPython terminal shells" (expected for --simple-prompt terminal). PASS.

## Tool versions
pip (dev .venv) 26.3; pip (miniforge on PATH) 26.2.2; uv 0.13.13; conda 26.9.4; mamba 2.9.0; IPython (dev .venv) 9.19.1, Python 3.11.18 (dev env); IPython 9.19.1 in the 3.13 smoke venv; mypy 2.4.1 (compiled: yes).

## Notes owed from pre-flight (Step 5)
- F14: public-surface removals: davos.config.conda_env, davos.config.conda_envs_dirs, davos.core.core.check_conda, and the other B9 deletions (capture_stdout, get_previously_imported_pkgs, pip_install_package, run_shell_command, pip_installed_pkgs_regex etc.). External code touching these breaks (0.3.0).
- F15: two stub-based confirm_install notebook tests (test_smuggle_confirm_install_yes / _no) stub core.prompt_input via the module; per the 2026-12-10 maintainer decision the _no test smuggles termcolor (the stub is kept).
- F19: pip discovery never raises at import (`_find_default_pip_executable() -> str | None`); `davos.require_pip('>=22.3')` raises DavosError when pip is missing (test_require_pip_without_pip_raises_davos_error).
- F20: consent is requested at `project = None` (when davos.project is first set to None), not at import (deviation noted in T11).
- F31: uv's JSON dry-run output is labelled `"schema": {"version": "preview"}` (uv 0.13.13); the uv installer parses a preview-schema format that may change.
- F33 (informational, no M1 action): mypy checks only the .pyi when a sibling .py exists, and stubtest checks only that signatures agree, so new implementation bodies are not type-checked.

## Round 2 (maintainer rulings on the stubtest block) - RESOLVED
- Stubtest command corrected (explicit installers submodules dropped; the package covers them): `DAVOS_HOME=$(mktemp -d) .venv/bin/python -m mypy.stubtest davos.core.onion davos.core.transform davos.core.process davos.core.installers davos.core.project davos.core.consent davos.core.engine davos.core.loaders` -> `Success: no issues found in 13 modules`.
- `__all__` in the stubs of those modules and of installers/{__init__,base,pip,uv,conda,specs} changed from `list[Literal[...]]` to plain lists matching runtime. Other stubs keep the original idiom (noted for M2).
- `InstallerName`: runtime alias is now `InstallerName: TypeAlias = Literal["pip"] | Literal["uv"] | Literal["conda"] | Literal["mamba"]` in davos/core/onion.py (a plain `Literal[...]` alias is not seen as a Union by stubtest; the union spelling is; no allowlist needed).
- `get_project` stub parameter renamed `name` -> `project_name` (davos/core/project.pyi); no other name drift reported.
- CI: `timeout-minutes: 30` on the `tests` job; actionlint: no output.
- Re-run of all checks: pytest 484 passed, 4 skipped (colab x3; test_expected_ipython_version "runs when IPYTHON_VERSION != 'latest'" is an accepted version-matrix skip); freeze before/after identical; mypy clean (27 files); pylint exit 0 (10.00); stubtest Success; smoke 3.11 and 3.13 print 0.9.0 + table and None; IPython 9.19.1 session prints 0.9.0, no traceback.
