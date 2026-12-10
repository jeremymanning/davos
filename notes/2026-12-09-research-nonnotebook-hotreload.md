# Research: davos 0.3.0, non-notebook support (Q1) and avoiding kernel restarts (Q2)

Date: 2026-12-09. Branch: `001-uv-conda-platform-support`. No repo code was changed. All proof-of-concept (PoC) code lives in the session scratchpad (`/private/tmp/claude-501/s/077417489320/scratchpad/`, poc1 to poc4), which is temporary. A research subagent checked each URL below on 2026-12-09 (WebFetch, gh, PyPI JSON API). Items marked UNVERIFIED were not confirmed.

---

## 0. Prior maintainer thinking (GitHub issues)

- **#27, "add Pure (non-interactive) Python implementation"** (open; labels `enhancement`, `pure Python`). The body is empty and it has no comments.
- **#12, "provide a way to indicate that imported modules should also be parsed for smuggle statements"** (open, 2021). Quote: "I think this should only apply at a depth of 1 ... useful for a simple setup where you have, say, `main.py` script and `helpers.py` scripts ... We could implement this as some sort of comment ... or as some variation on the smuggle statement (`smuggleR`...)". Also: "because you can import pure Python modules from Jupyter/Colab notebooks, we'll want to make this work in IPython as well."
- **#3 (closed)** is about importing a just-installed module without a restart. It uses `importlib.reload`.
- **#105 (open)** proposes `davos enhance notebook.ipynb`, a CLI that rewrites imports to smuggle plus onion comments. jeremymanning replied: "Seems like a great idea! (But for a future release)".
- **#96 (open)** asks for a per-notebook requirements.txt. It is related to the PEP 723 export idea below.

## 1. Current state of plain-Python support (found by running it)

The scratch venv had Python 3.12 and davos installed from a copy of the working tree. `import davos` fails in plain Python, for four reasons in sequence:

1. `davos/core/exceptions.py:24` does `import IPython` unconditionally. `davos/core/project.py:58-60` imports `ipykernel` and `IPython.display`/`IPython.terminal`. Neither IPython nor ipykernel is in `install_requires` (setup.cfg:41-43 lists only `packaging` and `importlib_metadata`). Result: `ModuleNotFoundError: No module named 'IPython'`, and later `'ipykernel'`.
2. `config._find_default_pip_executable` raises `DavosError: Could not locate a 'pip' executable` in a `uv venv`, which has no pip. This happens even though uv is available.
3. `davos/implementations/python.py: generate_parser_func` raises `NotImplementedError("davos does not yet support non-interactive Python environments")` at import time (`implementations/__init__.py:115`).
4. After I patched (3) in the scratch copy, two more problems appeared:
   - `smuggle()` binds names via `config.ipython_shell.user_ns[...]` (core.py ~1308), so it fails with `AttributeError: 'NoneType' object has no attribute 'user_ns'`.
   - `python.py:_run_shell_command_helper` does `shlex.split` + `Popen`. It cannot run the Project install command `PYTHONUSERBASE="..." pip install --user ...` and fails with `FileNotFoundError: 'PYTHONUSERBASE=...'`.
   - Inside a venv, `pip install --user` is refused outright: `ERROR: Can not perform a '--user' install. User site-packages are not visible in this virtualenv.` The default Project mechanism (PYTHONUSERBASE + `--user`) therefore does not work in any venv-based interpreter. This probably affects venv-based Jupyter kernels too. Not tested in Jupyter.

Side observation (not investigated): `parse_line('smuggle os.path')` emits `smuggle(name="os.path", as_=None)`, and `smuggle()` then binds `user_ns["os.path"]`. Plain `import os.path` binds `os`. This may be a latent bug.

**To-do for 0.3.0 regardless of design:**
- Make IPython and ipykernel imports lazy or conditional.
- Allow uv (no pip) as the default installer.
- Run commands with an `env=` dict rather than shell-prefix strings.
- Make `smuggle()` return the object and let the caller bind it.
- Decide on Projects inside venvs: use `--target`/`--prefix` with a sys.path insert, or a real per-project venv.

---

## Q1. Non-notebook environments

### (a) A `sys.meta_path` finder that installs on a miss. Feasible, with tight scoping.

Docs:
- https://docs.python.org/3/reference/import.html: "These finders are queried in order to see if they know how to handle the named module." A finder "returns `None`" if it cannot handle the module, and the search continues.
- PEP 451: https://peps.python.org/pep-0451/
- https://docs.python.org/3/library/importlib.html (`MetaPathFinder.find_spec`): "If a spec cannot be found, `None` is returned."

A finder appended to the end of `sys.meta_path` is reached only after every normal finder has failed.

**PoC 1 (ran it):** `scratchpad/poc1/autoinst.py`, about 110 lines, in a fresh `uv venv` on Python 3.12.11. Mechanism:
- An appended finder that handles top-level names only (`path is None`).
- It walks `sys._getframe` past `<frozen importlib...>` frames to the frame that executed the `import`.
- It acts only if that file is not under the `purelib`/`platlib`/`stdlib` paths.
- It uses `ast` to skip imports inside `try:` blocks whose handler catches `ImportError`, `ModuleNotFoundError`, `Exception`, or everything.
- It reads the import line via `linecache.getline(file, frame.f_lineno)` and takes a trailing `# pip: <spec>` as the requirement.
- It maps import names to distribution names with an alias table (`PIL`→`pillow`, `sklearn`→`scikit-learn`, ...).
- It guards against recursion with an in-progress set and an RLock.
- It installs with `uv pip install --python sys.executable`, or `python -m pip`, then calls `importlib.invalidate_caches()` and re-queries the other finders.

Results:
- `import tabulate   # pip: tabulate==0.9.0` installed tabulate 0.9.0 from the onion-style comment on the plain `import` line, and the import succeeded.
- `from art import text2art` installed `art` (6.5).
- Third-party code was not touched:
  - tabulate's own optional `import wcwidth` (inside try/except in site-packages) was logged `skip-nonuser`.
  - A fake site-packages lib's `try: import ujson except ImportError` was skipped.
  - An unguarded `import simplejson` inside site-packages was also skipped. It raised `No module named 'simplejson'`, as normal Python would.
- A user-file `try: import definitely_not_a_real_pkg_xyz except ImportError:` was skipped (`skip-guarded`).

Design notes and limits:
- **Optional-dependency danger.** The danger is real: tabulate does `try: import wcwidth`, and an unscoped hook would have installed it. Two layers fix it: (1) only act when the importing frame is in a user file, i.e. `__main__` or a file outside site-packages/stdlib; (2) never act inside a try/except-ImportError. Python 3.11+ `co_positions`/exception tables could make (2) exact. The AST heuristic was enough in the PoC.
- **Version constraints.** A miss-only hook cannot enforce `# pip: tabulate==0.9.0` when another version is already installed, because it never fires. Enforcing it needs a prepended finder for import lines that carry an onion comment. That finder would check `importlib.metadata.version()` against the spec with `packaging`, then install. It should cache per (file, line) so the check is cheap. Not built in the PoC; this is a design note.
- **Name mapping.** Use three sources:
  - `importlib.metadata.packages_distributions()` for already-installed packages. https://docs.python.org/3/library/importlib.metadata.html: "Return a mapping from the top level module and import package names ... to the names of the distribution packages". It covers installed packages only.
  - A shipped alias table for misses. pipreqs ships one (`pipreqs/mapping`, lines like `sklearn:scikit-learn`, `yaml:PyYAML`). snoozy has `DEFAULT_DISTRIBUTIONS`.
  - The onion comment, which always wins.
- **Recursion.** The installer runs in a subprocess, so pip/uv do not import through the hook. The in-process guards are the in-progress set and the re-query that skips itself. Neither caused trouble in the PoC.
- **REPL.** In the plain `python` REPL the filename is `<stdin>`. The PoC allows that, but `linecache` has no source for `<stdin>`, so onion comments cannot be read there. In Python 3.13+ the new REPL registers input in linecache (UNVERIFIED).
- **Precedent** (all old or unmaintained; none scopes to user files):
  - pipimport (https://github.com/chaosct/pipimport) replaces `__import__`; last release 2013.
  - autoinstaller (https://github.com/mdipierro/autoinstaller) uses a meta_path hook with `find_module` and easy_install; 2016.
  - pyautoinstall (https://github.com/ajratnam/pyautoinstall), 2021, "unstable".
  - pip-autoinstall, auto-install, install-on-import and import-install are not on PyPI.

**Snoozy** (https://github.com/ContextLab/snoozy, read README and source tree). It is a library for package authors: a host package declares extras, and `lazy_import()`/`require()` install only what the host's own metadata declares. It is not a general import hook and is not meant to install arbitrary user imports. Its README: "Only what the host declares is installed ... A library the host does not declare is never installed."

davos should reuse its safety machinery (it is MIT and from the same lab; snoozy needs Python ≥3.10):
- Pin every distribution that already has modules imported, via a pip constraints file. "A loaded package is never replaced ... installer either finds versions of the new packages that work with the loaded ones, or fails before changing anything", which raises `RestartRequiredError`.
- Installer selection: pip, then `uv pip install --python`, then ensurepip.
- Installs run in a private temporary directory, with `python -I -m pip` and `uv --no-config`.
- Install on `ModuleNotFoundError` only; any other ImportError passes through unchanged.

Wrapping snoozy whole does not fit, because its trust model is "host declares extras". Its `_install.py` and `_versions.py` pieces (constraints from imported distributions, installer selection) fit well as a dependency or a vendored copy. Note that davos supports Python 3.6+ and snoozy needs 3.10+.

### (b) `sys.excepthook` or catch-and-rerun. Weak; not recommended.

An excepthook runs after the script has died. Rerunning means re-executing the whole script, which repeats side effects. In IPython, `set_custom_exc` can catch `ModuleNotFoundError` per cell and rerun the cell, which is less bad. Even so, the meta_path finder is strictly better: it intercepts before the exception exists.

### (c1) Source codec, `# coding: davos`. Works, but fragile; do not make it primary.

**PoC 3 (ran it):**
- `site-packages/davos_codec.pth` contains `import davos_codec_boot`. That module registers a lazy codec search function, and davos is imported only when the `davos` encoding is requested.
- A script whose first line is `# -*- coding: davos -*-` and second line is `smuggle tabulate    # pip: tabulate==0.9.0` was run as plain `python codec_script.py` on Python 3.12.
- It worked: it installed tabulate 0.9.0 (downgrading the 0.8.10 left by the previous test) and printed the version.
- Startup cost of the `.pth` was negligible because of the lazy import. `import davos` itself takes about 0.2 s, versus about 0.01 s for a bare interpreter.

Against it:
- PEP 829 (https://peps.python.org/pep-0829/, Final, Python 3.15) deprecates `import` lines in `.pth` files. https://docs.python.org/3/library/site.html: ".pth file lines starting with import are deprecated" and they "will be silently ignored in Python 3.18 and 3.19". The replacement is `<name>.start` entry-point files.
- future-fstrings, the canonical example, is archived and marked DEPRECATED (https://github.com/asottile-archive/future-fstrings). Its README notes the `.pth` route fails under PYTHONPATH-style deployments.
- pyxl3 (https://github.com/gvanrossum/pyxl3) is also archived.
- Every linter, formatter and IDE sees an unknown encoding.

Verdict: offer it at most as an opt-in extra (`pip install davos[codec]`), and migrate to `.start` files when 3.15 lands.

### (c2) Import-hook source transformer, so `smuggle` works in `.py` modules. Recommended; it addresses #12.

**PoC 2 (ran it):** `scratchpad/poc2/davos_hook.py` plus a patch to the scratch copy of `davos/implementations/python.py`.
- `generate_parser_func(parse_line)` becomes a whole-module transformer. It uses `tokenize` to find logical-line boundaries, sends each line matching `smuggle_statement_regex` through davos's existing `parse_line`, and pads with newlines so line numbers are preserved.
- A second pass (with `ast`) turns each emitted `smuggle(...)` call into an assignment, e.g. `tb = smuggle(name="tabulate", as_="tb", ...)`, so names bind in the current scope. That covers function locals too, which is impossible by writing to `f_globals`/`user_ns`.
- `smuggle()` returns the object when there is no IPython shell (patched in the scratch copy).
- A `MetaPathFinder` prepended to `sys.meta_path` wraps `PathFinder`. For `.py` files outside site-packages/stdlib it returns a `SourceFileLoader` subclass whose `source_to_code` runs the transformer when the bytes contain `smuggle`.

Results with `main.py` + `helpers.py`:
- `smuggle tabulate as tb  # pip: tabulate==0.8.10` downgraded tabulate 0.9.0 to 0.8.10 and bound `tb`.
- A parenthesized multi-line `from art smuggle (text2art,\n art)` worked.
- `import helpers`, where helpers.py contains `smuggle termcolor # pip: termcolor==2.4.0`, was transformed by the import hook and termcolor 2.4.0 was installed.
- A `smuggle colorama` nested inside `def f(): if True:` installed colorama 0.4.6 and bound it as a local.
- The deliberate `1/0` on line 18 was reported at `main.py, line 18`, so line numbers are preserved.
- **Reload path:** a script that ran `import tabulate` (0.9.0), then `smuggle tabulate # pip: tabulate==0.8.10`, ended with `tabulate.__version__ == 0.8.10` and `sys.modules` updated. davos's existing reload logic works in plain Python for pure-Python packages.

Gotcha found and handled: **bytecode caching.** If the transformed code were written to `__pycache__`, a later run without davos would load the cached `.pyc` (the mtime still matches) and fail with `NameError: smuggle` rather than a clear SyntaxError. The PoC overrides `set_data` to write nothing, and no `__pycache__` appeared. A production version could instead write to a separate cache tag, e.g. via `cache_from_source(..., optimization="davos")`.

Scope for #12: hooking all user files (outside site-packages) is simpler and safer than "depth 1". Because the transformer only acts when the bytes contain `smuggle` and the regex matches at the start of a logical line, ordinary user modules are unaffected. A depth-1 opt-in is still possible. Prior art:
- `ideas` (https://aroberge.github.io/ideas/docs/html/): "it is possible to run code with a modified syntax using import hooks". Active; last push 2026-10.
- macropy (https://github.com/lihaoyi/macropy): last commit 2020; effectively unmaintained.

### (d) `davos run script.py` / `python -m davos script.py` and a REPL. Recommended as the main entry point.

The `__main__` script is compiled by the interpreter before any hook can run, so a runner is the only robust, non-codec way to allow `smuggle` syntax in the entry script itself.

- **PoC 2** (`python -m davos_hook main.py`): read the source, transform it, `compile(..., filename)`, and exec it in a fresh `__main__` module with `sys.argv` and `sys.path` fixed. This worked (results above).
- **PoC REPL** (`davos_repl.py`): a `code.InteractiveConsole` subclass that overrides `runsource` to run the transformer. Piped input `smuggle colorama as cr  # pip: colorama==0.4.6` followed by `print(cr.__version__)` printed `repl: 0.4.6`.
- For scripts that only use plain `import` lines with `# pip:` comments, the (a) finder also works under bare `python script.py` after `import davos`. Users can then keep valid Python syntax, which tools understand.

### (e) PEP 723 and `uv run`: the modern alternative, and how to interoperate

- PEP 723 (https://peps.python.org/pep-0723/, Final) defines a `# /// script` TOML block with `dependencies = [...]`. Reference regex: `(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s(?P<content>(^#(| .*)$\s)+)^# ///$`.
- `uv run script.py` (https://docs.astral.sh/uv/guides/scripts/): "uv will automatically create an environment with the dependencies necessary to run the script". Dependencies are added with `uv add --script`. pipx also runs PEP 723 scripts.
- Versus davos: PEP 723 resolves everything up front into an isolated, cached environment, which is better for scripts. It does not exist for notebooks, and it can't do mid-session installs.

Interop ideas, all cheap:
1. **`davos export script.py|notebook.ipynb`.** Collect every smuggle and onion comment and emit a PEP 723 block or a requirements file. This also covers #96 and complements #105 `davos enhance`.
2. **`davos run` reads an existing `# /// script` block.** Treat its dependencies as onion comments for the matching imports, and pre-install them all at once before executing.
3. **`davos run --uv`.** Transform the source, write a temporary file with a generated PEP 723 block, and hand it to `uv run`. This gets uv's isolated, cached environments for free; it would fit naturally with the uv installer on this branch.

Existing related tools: pipreqs (0.6.0, 2026-12) and pigar (2.2.0, 2025-11) generate requirements files from imports; they are static, not runtime. lazy-loader handles lazy imports only.

### Q1 recommendation

Do the following, in order:
1. Make `import davos` work without IPython, ipykernel or pip (the section 1 to-do).
2. Add **`davos run script.py`** (console entry point plus `python -m davos`) and a `davos` REPL (`python -m davos` with no arguments). Both use the existing `parse_line` with the logical-line, tokenize-based whole-module transformer and assignment binding from PoC 2.
3. Install the **import-hook source transformer** for user modules. This resolves #12 for scripts, and in IPython it lets notebooks import local `.py` files that contain smuggle.
4. Offer an **opt-in auto-install finder** (`davos.autoinstall(True)`, or on by default only under `davos run`) for plain `import x  # pip: spec` lines. Scope it to user files and skip try/except-ImportError blocks. Borrow snoozy's constraints-pinning and installer selection.
5. Add `davos export`/PEP 723 interop. Leave the `# coding: davos` codec as at most an undocumented extra, because `.pth` import lines are deprecated in 3.15.

---

## Q2. Avoiding kernel restarts after a C-extension version change

### How davos does it today

`davos/core/core.py:1147-1290` works as follows:
1. Install, then `importlib.invalidate_caches()`, then reload `pkg_resources`.
2. Parse "Successfully installed ..." from installer stdout to find previously imported packages (`get_previously_imported_pkgs`).
3. For each such package: pop `pkg.*` submodules from `sys.modules`, delete their attributes from the parent, and `importlib.reload(pkg)`.
4. On `ImportError`/`RuntimeError`, restore the old modules and record the package as a failed reload.
5. If any reloads failed:
   - `auto_rerun=True` calls `auto_restart_rerun`.
   - Non-interactive mode raises `SmugglerError`.
   - Otherwise `prompt_restart_rerun_buttons` is called and a "partially reloaded" warning is issued.

The Jupyter implementations (`implementations/jupyter.py` + `js_functions.py`) inject JavaScript via `display(Javascript(...))` that uses the classic `Jupyter.notebook` global: `notebook.kernel.restart(...)`, `notebook.execute_cell_range(0, runningCellIndex+1)`, `get_selected_index`, and so on. The Python side then loops on `time.sleep(10)`, or polls the stdin ZMQ socket for the button reply.

Per environment:
- **Colab:** raises NotImplementedError for auto restart; shows Colab's own `pip_warning` restart button instead.
- **VS Code and PyCharm:** warn and ask for a manual restart.

### Does that still work in JupyterLab 4 / Notebook 7?

Almost certainly not. Inference from code and docs; not tested in a live JupyterLab this session.
- Notebook 7 is built on JupyterLab components. https://jupyter-notebook.readthedocs.io/en/latest/migrating/frontend-extensions.html: "Any extension developed for Notebook < 7 or NbClassic will not be compatible with Notebook 7 and upwards."
- JupyterLab's JavaScript output renderer evaluates code with `element`/`document`/`window` available and **no `Jupyter` global**, and untrusted notebooks need a trust click first. So `Jupyter.notebook.kernel.restart` throws a ReferenceError in the browser console.
- With `auto_rerun=True`, the Python side then sleeps forever. The cell hangs until the user interrupts it.

**This is a likely 0.3.0 bug; recommend a live Selenium test in JupyterLab 4 to confirm.**

Replacement options:
- **ipylab** (https://ipylab.readthedocs.io): "Control JupyterLab from Python notebooks". `app.commands.execute('notebook:restart-run-all')` exists in JupyterLab (notebook-extension). That command restarts and runs all cells, not "cells above", and `sessionDialogs.restart` may show a confirmation dialog. ipylab's last push was 2025-06. Plausible but untested.
- **Kernel self-restart without JavaScript.** `os._exit()` or `kernel.do_shutdown(restart=True)` makes the server's kernel restarter bring the kernel back. Re-executing cells still needs the frontend. UNVERIFIED in detail.

### Can C extensions be hot-reloaded in CPython? No, for numpy, pandas and similar.

Sources:
- importlib docs (https://docs.python.org/3/library/importlib.html, `reload`): "It is generally not very useful to reload built-in or dynamically loaded modules ... extension modules are not designed to be initialized more than once".
- PEP 489 (https://peps.python.org/pep-0489/): "Reloading an extension module using importlib.reload() will continue to have no effect". CPython never `dlclose`s extension modules, so a new `.so` with the same symbols cannot replace one that is already mapped.
- NumPy, `numpy/_core/src/multiarray/multiarraymodule.c` (https://github.com/numpy/numpy/blob/main/numpy/_core/src/multiarray/multiarraymodule.c): `if (module_loaded) { PyErr_SetString(PyExc_ImportError, "cannot load module more than once per process");`. The same guard is in linalg, fft and _simd, and is tested in `numpy/tests/test_reloading.py`.

**PoC 4a (ran it):** scratch venv on Python 3.12 with numpy 2.1.3 imported; then `uv pip install numpy==2.2.6` in-process.
- `importlib.reload(numpy)` raised `ImportError: Error importing numpy: you should not try to import numpy from its source directory...`. That message is misleading.
- Purging `numpy*` from `sys.modules` and re-importing raised `AttributeError: 'numpy.ufunc' object has no attribute '__module__'`. The new Python files are mixed with the old, still-loaded C core, which leaves the process broken.
- With the same version (no change), reload and purge-plus-reimport only produced `UserWarning: The NumPy module was reloaded (imported a second time)...`. That is consistent with the cached extension module being reused.

**Subinterpreters.**
- PEP 684 (per-interpreter GIL, 3.12) and PEP 734 (`concurrent.interpreters`, 3.14) are Final.
- https://docs.python.org/3/library/concurrent.interpreters.html: "not all PyPI packages support use in multiple interpreters yet".
- NumPy declares `Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED`. Tracking issues are https://github.com/numpy/numpy/issues/24755 and https://github.com/numpy/numpy/issues/32451 (open; planned work).

**PoC 4b (ran it):** Python 3.14.10 venv with numpy 2.5.5.
- `concurrent.interpreters.create().exec("import numpy")` failed with `ImportError: module numpy._core._multiarray_umath does not support loading in subinterpreters`.
- Pure-Python tabulate imported fine in a subinterpreter.

Even when numpy does support subinterpreters, extension `.so` files are process-global (no dlclose), so two numpy versions in one process stay doubtful. The user's objects also live in the main interpreter. Subinterpreters are not a path to hot-swapping.

### Practical alternatives, ranked

1. **Detect the conflict before installing (do this first; cheap).**
   - Run the installer as a dry run: `pip install --dry-run --quiet --report - <spec>` (verified on pip 26.3: JSON `install` list `[('numpy','2.1.3')]`), or `uv pip install --dry-run` (verified: "Would uninstall ... - numpy==2.2.6 + numpy==2.1.3").
   - Intersect the packages that would change with `sys.modules`, mapped through `packages_distributions()`.
   - If an already-imported distribution containing compiled modules would change, do **not** install mid-session. Tell the user, or trigger restart+rerun, **before** breaking the environment.
   - Alternatively, adopt snoozy's approach: pin every imported distribution in a constraints file so the resolver must work around loaded packages or fail cleanly.
   - Today davos installs first and finds out afterwards, which leaves on-disk files that no longer match the loaded modules.
2. **Pre-scan the whole notebook or script for smuggle statements before anything runs.**
   - Scripts under `davos run`: trivially, transform and resolve all onions up front in one installer call. That also gives a consistent resolution, which is better than sequential installs.
   - Notebooks: on `import davos`, read the `.ipynb` from disk. davos already tries to locate the notebook path for Projects (`project.py`; it fails outside notebooks with "Failed to identify notebook path"). Parse every code cell with `smuggle_statement_regex` and install everything before the user's first heavy import.
   - Caveat: unsaved edits are not on disk. Treat the pre-scan as an optimization, with the per-statement smuggle as the source of truth.
   - This removes the most common restart case: `import numpy` in cell 1, then `smuggle numpy # pip: numpy==1.26` in cell 5.
3. **Restart+rerun that works on modern frontends.**
   - Classic Notebook/NbClassic: keep the current JavaScript.
   - JupyterLab 4/Notebook 7: replace it with an ipylab-based or small JupyterLab-extension command (restart, then run cells to the current one), or fall back to a clear manual instruction.
   - Never `sleep` forever unless the restart is confirmed. Add a timeout that degrades to the warning path. (Today, a ReferenceError in the browser leaves the kernel sleeping forever.)
   - Because of the pre-scan and the Project environment, the rerun picks up the new version on the first import.
4. **Pure-Python packages.** Keep the current dependency-ordered reload: pop submodules, reload dependencies first, then the smuggled package. PoC 2 confirmed it works in plain Python too. It has a known limitation, documented in closed #15: objects already bound by `from x import y` keep the old version. Optionally, warn when user globals hold objects from the old module, found by scanning `user_ns` for objects whose `__module__` starts with the package name.
5. **Do not attempt** in-process C-extension swapping, subinterpreters, or `IPython.lib.deepreload`. davos's own comments already note deepreload "is basically broken because it's *too* aggressive."

### Q2 recommendation

- Add a pre-install conflict check (dry-run or constraints) plus a pre-scan of all smuggle statements (notebook file or script).
- Replace the classic-Notebook-only JavaScript restart with a frontend-aware implementation (JupyterLab 4/Notebook 7 via ipylab or commands) that has a timeout fallback.
- Keep reload for pure-Python packages.
- Be explicit in the docs that a C-extension version change requires a process restart. This is a hard CPython and NumPy constraint, confirmed by PoC 4.

---

## PoC inventory

All PoCs are in `/private/tmp/claude-501/s/077417489320/scratchpad`, which is temporary. Venvs: `venv` (3.12.11), `venv314` (3.14.10).

| PoC | File | Result |
|-|-|-|
| 1 meta_path auto-install | poc1/autoinst.py, script.py | Installed tabulate==0.9.0 from `# pip:` on an import line and art on a miss. Skipped site-packages and try/except imports. |
| 2 runner + import-hook transformer | poc2/davos_hook.py, patch_installed_davos.py, proj/ | smuggle worked in the main script, in an imported module, in nested function scope, and with multi-line from-smuggle. Line numbers were preserved and no pyc was written. Pure-Python reload worked. |
| 2b REPL | poc2/davos_repl.py | Worked: `smuggle colorama as cr` in the REPL. |
| 3 `# coding: davos` codec via .pth | venv site-packages davos_codec.pth + poc3/codec_script.py | Worked under plain `python script.py` on 3.12. .pth import lines are deprecated in 3.15. |
| 4a numpy swap in-process | poc4/c_ext_reload.py | `reload` raised ImportError; purge+reimport gave AttributeError, so the process is broken. |
| 4b numpy in a subinterpreter | poc4/subinterp.py | "does not support loading in subinterpreters" (numpy 2.5.5, py3.14). |
| dry-run detection | pip/uv `--dry-run` | Both report pending version changes before installing. |
