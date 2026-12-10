# WIP review: branch `001-uv-conda-platform-support` (uncommitted work)

Date: 2026-12-09. Reviewer: Claude (read-only review; no repo files changed except this note).

Scope: `git diff` of tracked files (config, core, exceptions, parsers, project, regexps,
implementations/__init__ and stubs, tests/test__environment_and_init.ipynb) plus the untracked
`davos/core/installers/*`, `davos/implementations/{vscode,pycharm}.py(i)` and the 5 new test notebooks.

## How this was verified

- Semantic (AST) diff of every tracked .py against HEAD to separate real changes from reformatting.
- Real runs in scratch venvs under `/private/tmp/claude-501/s/077417489320/scratchpad/` (NOT the repo):
  a copy of the WIP tree (`rv`, Python 3.11, IPython 8.39) and a `git archive HEAD` copy (`hv`)
  for baseline comparison. davos was driven through a real `IPython.core.interactiveshell.InteractiveShell`
  (`run_cell("smuggle ...")`), with PATH set so the kernel venv is not activated (as with a
  Jupyter kernelspec). Scripts: `review_run.py`, `review_run2.py` in that scratchpad.
- Real `uv` 0.13.13 and miniforge `conda` (dry-run only) were used.
- `mypy` (pinned 1.1.1 from setup.cfg, and latest) and `pylint` (latest) on WIP and HEAD copies.
- NOT verified: anything in real Jupyter/JupyterLab, VS Code, PyCharm, Colab or Windows; no real
  (non-dry-run) conda/mamba install (it would have modified the miniforge base env); the test
  notebooks were not executed through the Selenium harness.

## Summary verdict

Salvage, but the installer part needs substantial rework. The tracked-file changes are small in
substance (most of the 1,497+/913- diff is black-style reformatting) and the pip path is not
regressed. But: uv installs go to the wrong interpreter, conda/mamba smuggling crashes on every
use, the whole `davos/core/installers/` package is dead code, version verification is not wired in,
and the session notes overstate what is done ("ALL IMPLEMENTATION COMPLETE", "mypy pass").

---

## CRITICAL

### C1. Every `# conda:` / `# mamba:` smuggle crashes with `KeyError: 'editable'` (VERIFIED)
- `davos/core/core.py:511` does `installer_kwargs.pop("editable")`, but `conda_parser`
  (`davos/core/parsers.py:789-854`) is built with `argument_default=SUPPRESS` and has no
  `-e/--editable` argument, so the key is never present. Same for a missing `spec`
  (`core.py:510`; `spec` is `nargs="?"`, not required, for conda).
- Real run: `smuggle tomli_w  # conda: tomli-w --dry-run` -> `KeyError('editable')`.
- Also kills the conda->pip and mamba->pip fallback paths (the kwargs still come from conda_parser):
  verified `KeyError('editable')` right after the "Falling back to pip" warning.
- Fix: `installer_kwargs.pop("editable", False)`; make `spec` required for conda (mutually-exclusive
  group like pip, or `nargs=1`); pop `spec` with a clear error if absent.

### C2. Even after C1, conda post-install always raises `NotImplementedError` (VERIFIED by call)
- `smuggle()` calls `get_previously_imported_pkgs(installer_stdout, onion.installer)` (`core.py:1171`),
  which still starts with `if installer == "conda": raise NotImplementedError(...)` (`core.py:233-234`).
  So a successful conda install still ends in an exception. Mamba falls through to the pip
  regex, which never matches conda/mamba output -> previously-imported deps are never reloaded.
- Fix: implement conda/mamba output parsing (or use `--json` and parse `actions.LINK`), and route
  "mamba" the same way.

### C3. uv installs into the wrong Python (VERIFIED)
- `core.py:586-590` builds `uv pip install --system <args>`. `--system` makes uv pick the first
  *non-virtualenv* interpreter on PATH, not the kernel's `sys.executable`.
- Real run (kernel = scratch venv, not activated): `Using Python 3.9.6 environment at:
  /Applications/Xcode.app/.../Python3.framework/Versions/3.9` -> `Permission denied` on
  `/Library/Python/3.9/site-packages/`. With a writable system Python it would "succeed" and the
  package would still be unimportable in the kernel.
- `uv pip install --python <sys.executable> tomli-w==1.0.0` installed correctly into the kernel
  venv (verified).
- Fix: use `--python {sys.executable}` (or `config.python_executable`), never `--system`.
  The dead `UVInstaller.build_install_command` (`installers/uv.py:80`) has the same bug.

### C4. uv ignores davos Projects (the default in notebooks)
- The pip path installs into the project with `PYTHONUSERBASE=... pip install --user`
  (`core.py:579-583`); the uv path does nothing project-aware, so uv-smuggled packages bypass
  project isolation (they land in the interpreter's site-packages, or the wrong one per C3), and
  `use_project`'s sys.path juggling (`core.py:1048-1075`) no longer matches where things were
  installed. `uv pip install` rejects `--user` (verified: "pip's `--user` is unsupported").
- Fix: when `config.project` is set, use `uv pip install --python {sys.executable}
  --target {project.site_packages_dir}` (or `--prefix`), and add a test that checks the file
  location of the smuggled module.

### C5. conda installs into the wrong environment (VERIFIED with dry-run)
- `core.py:591-597`: `conda install -y -q <args>` with no `-p`. Dry-run of exactly that command
  from a non-conda kernel: `environment location: /Users/jmanning/miniforge3` (base env), not the
  kernel's env. T038 ("Handle conda environment targeting (-n, -p, CONDA_PREFIX)") is marked done,
  but only user-supplied `-n/-p` are passed through raw; there is no default targeting.
- Spec US2 #7 requires installing into the active env. Fix: default to `-p {sys.prefix}` unless the
  user gave `-n/-p` or `config.conda_env` is set; refuse (clear error) if `sys.prefix` is not a conda
  env (no `conda-meta/` dir), rather than silently installing into base.
- Also: when a Project is active, conda installs bypass the project entirely (there is no way to
  isolate conda installs that way); this should be documented or disallowed.

### C6. `tests/test__environment_and_init.ipynb` template placeholders were overwritten
- The diff replaces `"$GITHUB_USERNAME$"`, `"$GITHUB_REF$"`, `"$NOTEBOOK_TYPE$"`, `"$PYTHON_VERSION$"`,
  `"$IPYTHON_VERSION$"` with hard-coded `"ContextLab"`, `"test123"`, `"jupyter"`, `"3.9"`, `"latest"`.
  CI substitutes these placeholders, so this would make CI test the wrong ref. Revert this file
  (`git checkout -- tests/test__environment_and_init.ipynb`).

## HIGH

### H1. `davos/core/installers/` is entirely dead code
- Nothing in `davos/` imports it (only the new test notebooks do). `core.py` builds the uv/conda
  commands with ad-hoc string code in `Onion.install_cmd`. So tasks T014 ("Refactor existing pip
  logic ... into installers/pip.py"), T034 (PEP 440 -> conda translation), T023/T035/T044 are only
  true in the sense that files exist; the translation is never applied to real installs.
- The dead code also diverges from the live code (e.g. `PipInstaller._find_executable` uses
  `shutil.which("pip")` first, which is the wrong pip for a kernel; davos's real logic in
  `config._find_default_pip_executable` is careful about this).
- `MambaInstaller.build_install_command` (`installers/mamba.py:24-66`) is a verbatim copy of
  `CondaInstaller.build_install_command` (only the error message differs); pylint flags duplicates.
- Decide: either wire `Onion` to the installer classes (and delete the string-building branches
  in `install_cmd` / `_resolve_installer`), or delete the package. Do not keep both.

### H2. installers package breaks on the supported Python range (VERIFIED on 3.8.20)
- `installers/__init__.py:26` `_INSTALLER_REGISTRY: dict[str, type[Installer]] = {...}` and
  `def get_available_installers() -> list[str]` are evaluated at import time ->
  `TypeError: 'type' object is not subscriptable` on Python < 3.9. setup.cfg claims 3.6-3.11.
  `subprocess.run(capture_output=..., text=...)` in all installers needs 3.7+.
- The new notebooks import `davos.core.installers`, so they would fail on the 3.6-3.8 CI legs.
- Fix: `typing.Dict/List/Type` (or `from __future__ import annotations`, 3.7+ only) and
  `stdout=PIPE, universal_newlines=True`.

### H3. Fallback to pip reuses the other installer's arguments
- `_resolve_installer` (`core.py:676-742`) swaps the installer name but keeps `args_str` and
  `installer_kwargs` parsed by the uv/conda parser. For conda->pip, `-c conda-forge` becomes
  pip's `-c` = *constraints file* -> wrong/failed install; conda specs like `numpy=1.21` are invalid
  for pip. (Currently masked by C1.)
- Fix: on fallback, re-parse the onion args with `pip_parser` and raise a clear
  `OnionArgumentError` if they are not valid pip args (or strip known conda-only flags and warn).
- `_resolve_installer` raises `OnionParserError` (a `SyntaxError` subclass meant for the parse
  stage) at *runtime*; use `InstallerError`/`SmugglerError` instead.

### H4. uv parser accepts options uv rejects (VERIFIED)
- `uv_parser` accepts `--no-input` and `-I/--ignore-installed` (`parsers.py:717-721, 770-776`), but
  `uv pip install --no-input ...` / `-I ...` -> "error: unexpected argument" (verified with uv 0.13.13).
  Since `install_cmd` passes the raw `args_str`, these fail at install time instead of parse time.
- Fix: drop them from `uv_parser` (map `--no-input` to "don't pass anything"; `-I` -> `--reinstall`),
  or translate args instead of passing the raw string.

### H5. conda version syntax crashes `is_installed` (VERIFIED, after simulating the C1 fix)
- `smuggle six  # conda: six=1.16.0` -> `version_spec="=1.16.0"` -> `SpecifierSet("=1.16.0")` raises
  `InvalidSpecifier` at `core.py:663-665` (outside the `try`). `pkg=ver` is the most common conda
  syntax; `pkg=ver=build` and `channel::pkg` also are not handled (`channel::pkg` is treated as a
  distribution name). Fix: translate conda match specs to PEP 440 for the local check (or catch
  `InvalidSpecifier` and return False).

### H6. uv output is not parsed for reloads (VERIFIED output format)
- `get_previously_imported_pkgs` only matches pip's `Successfully installed ...`. uv prints
  `Installed 1 package in 2ms` / ` + tomli-w==1.0.0` (and to stderr). So when uv upgrades an
  already-imported package, davos silently keeps the stale module (no reload, no restart prompt).
  Needs a uv regex (and capture of stderr).

### H7. davos cannot even be imported in a uv-created venv (VERIFIED; pre-existing but central to US1)
- `uv venv` creates envs without pip; `DavosConfig._find_default_pip_executable` raises
  `DavosError: Could not locate a 'pip' executable` at `import davos`. For a feature whose
  audience is uv users this is the first thing they will hit. When uv is available, pip should
  be optional (lazy lookup, or `uv pip` as the default installer).

### H8. Session notes/tasks overstate completion
- `notes/session-2026-01-06-platform-support.md` says "ALL IMPLEMENTATION COMPLETE - READY FOR MANUAL
  TESTING", "mypy: ✅ Pass", "pylint: ✅ 9.58/10 (only duplicate code warnings)", "Phase 9 ✅ Version
  verification infrastructure exists". None of the new smuggle paths had been run (C1 would have
  surfaced immediately). mypy and pylint results: see M1/M2. T054 claims Windows venv
  `Scripts` vs `bin` handling in `project.py`; there is none (see M5). Update notes and uncheck tasks.

## MEDIUM

### M1. mypy: WIP adds errors; and mypy does not check the .py implementations at all
- Pinned mypy 1.1.1: HEAD = 1 error (`config.pyi:6` unused ignore); WIP = 3 errors (adds
  `parsers.pyi:40` and `parsers.pyi:57` unused `type: ignore`). Latest mypy: 5 errors.
- Because every module has a .pyi, mypy reads only the stubs; the bodies of the new installers,
  vscode/pycharm modules and the new `Onion` code are never type-checked. "mypy passes" says
  nothing about them.
- Stub drift: `SmuggleFunc.__call__` in `core.pyi:36-43` still has `installer: Literal["conda","pip"]`;
  `Onion.__init__` docstrings and `smuggle()` docstring (`core.py:442, 1108`) still say `{'pip','conda'}`.

### M2. pylint (latest): new warnings introduced by WIP
- `core.py:47` unused import `ParserNotImplementedError` (no longer used after conda parse support).
- `project.py:651, 680` raise-missing-from; `project.py:672` broad `except Exception`;
  `project.py:676` unused `import google.colab`; `parsers.py:782` invalid-name;
  `installers/base.py` unnecessary ellipsis (x6); `installers/pip.py:52` subprocess-run without
  `check`; `vscode.py:29`, `pycharm.py:28` useless-return; `config.py:574` line too long; plus
  new duplicate-code (installers pip/uv/conda/mamba, parsers pip vs uv `-e/--editable` block).
  Score 9.66 (WIP) vs 9.78 (HEAD).

### M3. Colab notebook path: behavior change, untested
- `project.get_notebook_path` (`project.py:659-681`) now calls
  `google.colab._message.blocking_request("get_ipynb")` and, on any failure, returns the constant
  `"colab-notebook"`, so all failing Colab notebooks share one project. The old REST-API path that
  worked on Colab is now unreachable for Colab (its `if config.environment == "Colaboratory"`
  branch inside the session loop is dead). Either keep the previous REST approach or test this on
  Colab before merging. (Not verified on Colab.)

### M4. VS Code / PyCharm detection is env-var based and leaks
- `config.py:199-202` sets environment `"VSCode"` whenever `VSCODE_PID` is set, which includes any
  Jupyter/IPython launched from a VS Code integrated terminal (then `get_notebook_path` looks for
  `__vsc_ipynb_file__`, fails, and the user silently gets the shared fallback project, and loses
  the Jupyter restart buttons). `project.py:648-655` checks env vars directly instead of
  `config.environment`, which is inconsistent. Prefer detecting `"__vsc_ipynb_file__" in user_ns`.
  I do not know whether VS Code kernels reliably have `VSCODE_PID`; not verified.
- `auto_restart_rerun` in vscode/pycharm raises `NotImplementedError` when `auto_rerun=True`; a
  warning + the manual-restart message would be friendlier. `prompt_restart_rerun_buttons` both
  prints and warns (duplicate message).

### M5. Windows claims (T049-T056) are not substantiated
- The project install command uses POSIX shell env-prefix syntax `PYTHONUSERBASE="..." pip ...`
  (`core.py:582`), which does not work in `cmd.exe`; `'<'`/`'>'` quoting in `install_cmd` is also
  POSIX-only. `SITE_PACKAGES_SUFFIX` (`project.py:82-84`) is the POSIX `lib/pythonX.Y/site-packages`
  layout; Windows user-site layout under PYTHONUSERBASE is `PythonXY\site-packages`. These are
  pre-existing, but they are exactly what T049-T054 claim to have fixed. Not verified on Windows.

### M6. Dead/duplicated config
- `DavosConfig.conda_avail` added in `config.py:465-474` is overwritten at import time by
  `davos/implementations/__init__.py` (`DavosConfig.conda_avail = property(_conda_avail_fget, ...)`),
  so the new CONDA_EXE/`which` logic never runs. The test `test_conda_avail_property` compares the
  real (implementations) value to a CONDA_EXE/which check, so it can fail spuriously.
- `config.default_installer` is never read anywhere (bare `smuggle x` always uses pip).
- New fields (`uv_avail`, `mamba_avail`, `default_installer`, `fallback_to_pip`) are not in
  `DavosConfig.__repr__`.

### M7. Version verification (Phase 9) not wired
- `installers/version.py` and `VersionMismatchError` are never used by `smuggle()`.
  `VersionMismatchError` subclasses `InstallerError` and renders as "Command 'version check: six>=2'
  returned non-zero exit status 1", which reads like a failed shell command.
- `translate_pep440_to_conda` bug (VERIFIED): `"~=1.21.3,~=1.21.4"` -> both clauses replaced with the
  first match's bounds (`>=1.21.3,<1.22.0,>=1.21.3,<1.22.0`), because `_COMPATIBLE_RELEASE_RE.sub`
  substitutes a fixed string. Use a replacement function.

### M8. Smuggle cache never hits (pre-existing, but T084 claims to address cache)
- `smuggle()` stores `config.smuggled[pkg_name] = onion.cache_key` (`core.py:1316`) but
  `is_installed` checks `self.args_str == config._smuggled.get(self.cache_key)` (`core.py:616`):
  different key and different value, so this shortcut never fires. Same at HEAD.

## LOW / STYLE

- L1. The diff is dominated by unrequested black-style reformatting (single -> double quotes,
  rewrapped calls) across 13 files, which hides the real changes. Worst case: `regexps.py`, where the
  hand-indented `smuggle_statement_regex` lost all its structural indentation (AGENTS.md: "NEVER
  modify smuggle_statement_regex without extensive testing"). I verified the compiled pattern is
  byte-identical to HEAD except `pip|conda` -> `pip|uv|conda|mamba`, so it's safe, but readability
  is much worse. Recommend reverting formatting-only hunks and keeping only semantic changes.
- L2. `import os` inside `Onion.install_cmd` (`core.py:596`); move to module top.
- L3. Warning text: "uv is not available. Install with: pip install uv Falling back to pip." (missing
  period between sentences, `exceptions.py` `InstallerNotAvailableWarning`).
- L4. `installers/version.py` imports `importlib.metadata` with `try/except ImportError`, unlike
  the rest of davos which checks `sys.version_info`; fine, but inconsistent.

## Test notebooks (new)

- They don't follow the repo convention: no `$GITHUB_USERNAME$`/`$GITHUB_REF$` header cell, no
  `install_davos(source='github', ...)`; instead `!pip install davos` from PyPI if missing and
  `utils.py` fetched from `main`. Under CI/Colab they would test released davos, not this branch.
- Large parts only test the dead `installers` package (`test_uv_installer_class`,
  `test_*_build_command`, `test_pep440_*`, `test_pip_installer_verify_version`), or `hasattr`/exists
  style checks (`test_vscode_implementation_exists`, `test_pathlib_path_usage`,
  `test_*_uses_shutil_which`). These pass regardless of whether smuggling works.
- No test performs a real conda/mamba smuggle when conda is available (would have caught C1/C2/C5).
  The only conda smuggle test runs when conda is *absent* (fallback), and that path also hits C1.
- `test_smuggle_with_uv_version_constraint` smuggles `six`, which is almost always already installed,
  so uv is never invoked; it passes vacuously. The uv tests never check *where* the package landed
  (would have caught C3/C4).
- VS Code/PyCharm/Colab tests are all `skipif` outside those environments; CI has no such runners,
  so they never run. The CI workflow (`.github/workflows/ci-tests-jupyter.yml`) does not install uv,
  conda or mamba, so most installer tests would skip.
- T048/T057/T065/T072/T079 notebooks named in tasks.md (`test_windows_compat`, `test_vscode_compat`,
  `test_pycharm_compat`, `test_colab_enhanced`, `test_multi_smuggle`) don't exist; a combined
  `test_platform_compat.ipynb` exists instead.

## Pre-existing problems found along the way (not caused by WIP, still need fixing)

- P1. davos is broken on IPython 9 (latest, 9.19.1): `ipython_post7.py:7` imports
  `IPython.core.inputtransformer`, removed in IPython 9 -> `ModuleNotFoundError` at `import davos`
  (VERIFIED). AGENTS.md says the matrix includes "IPython latest".
- P2. `config.py:187-190` references `IPython.terminal.interactiveshell.TerminalInteractiveShell`
  after a bare `import IPython`; with a non-terminal `InteractiveShell` this raised
  `AttributeError: module 'IPython' has no attribute 'terminal'` (VERIFIED in a bare shell; I did
  not check whether ipykernel happens to import `IPython.terminal` first).
- P3. Projects don't work when the kernel is a virtualenv (VERIFIED identical at HEAD and WIP):
  `pip install --user` -> "Can not perform a '--user' install. User site-packages are not visible in
  this virtualenv." With `davos.project = None`, pip smuggling works (VERIFIED, both HEAD and WIP).
- P4. M8 (cache) and M5 (Windows) above.

## Untracked clutter (do not commit)

- `.venv-test/` (276 MB virtualenv; only its `__pycache__` dirs are gitignored, the rest would be added
  by `git add -A`). Add `.venv*/` to `.gitignore` or delete.
- `.opencode/` (6.3 MB, includes `node_modules/`, `bun.lock`) and `.specify/` (speckit scaffolding):
  tool state; ignore or keep out of commits.
- `expand-support/`: contains only nested `.opencode/` and `.specify/` copies; delete.
- `geckodriver.log`, `davos/**/__pycache__/`, `.mypy_cache/`, `.pytest_cache/`, `.ruff_cache/`:
  already ignored (gitignore or self-ignoring caches), fine.
- `AGENTS.md`, `davos/core/AGENTS.md`, `davos/implementations/AGENTS.md`, `specs/`, `notes/`: decide
  deliberately whether these belong in the repo (they're project docs written by agents).
  `AGENTS.md` contains descriptive statements about the project; review before publishing.
- No credentials/secrets were found by a keyword grep of the untracked dirs.

## Suggested order of work

1. Revert `tests/test__environment_and_init.ipynb` (C6) and the formatting-only hunks (L1).
2. Fix C1/H5 (conda Onion construction), C3/C4 (uv `--python`, project `--target`), C5 (conda `-p sys.prefix`).
3. Decide on installers package (H1/H2): wire it into `Onion` or delete it.
4. Fix fallback re-parsing (H3), uv parser options (H4), output parsing for uv/conda (C2/H6).
5. Rewrite the new notebooks to the repo's header convention and make them assert real behavior
   (install location, installer actually invoked, a package not already installed).
6. Then Phase 9 (version verification) and platform work; correct the notes/tasks checkboxes.
