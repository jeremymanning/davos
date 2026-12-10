# davos open-issue triage for 0.3.0 (2026-12-09)

Read-only triage. Branch `001-uv-conda-platform-support` with uncommitted WIP (installers/, VSCode/PyCharm impls, reformatted core).
Sources: `gh issue view N` (body) + `gh issue view N --comments` for all 15 open issues; `gh pr list --state all`; `gh search issues colab`; working tree code.

Classes: **A** = clear path, include in 0.3.0. **B** = addressable, but the maintainer has to make a design decision first. **C** = not now / out of scope.
Sizes: S (< 1 day), M (1-3 days), L (> 3 days, or needs new CI or platform infrastructure).

## Summary table

|#|Title|Class|Size|0.3.0 theme overlap|One-line plan|
|-|-|-|-|-|-|
|117|readthedocs page|A|M|all (docs for uv/conda/Colab/scripts)|Sphinx+numpydoc+RTD; README -> quickstart, move grammar/internals to docs|
|116|README user-friendliness|A|S|docs|Do with #117: short pitch + quickstart; BNF moves to a "Grammar" page|
|113|Windows support|A|L|uv+conda (installer paths)|Fix pip.exe lookup, POSIX-only shell/env syntax, site-packages layout; add windows-latest CI|
|105|`davos enhance` CLI|B|M|non-notebook (CLI entrypoint), restarts|Decide if it's in 0.3.0; nbformat+ast rewrite import->smuggle with pinned onions|
|100|"complete" projects|B|M|uv+conda|`Project(name, complete=True)` persisted in project dir; adds `--ignore-installed`/isolated check|
|99|`configure` as context manager|A|S|-|Return an object whose `__exit__` restores `old_values` (already collected)|
|96|per-notebook requirements.txt|B|M|restarts, non-notebook|`davos.smuggle_requirements(path)` installs into project up front; plain imports then work|
|86|doc `--dry-run` disallowed|A|S|uv+conda|README line; also drop `--dry-run`/`--json` from WIP conda parser|
|55|conda refactor/config fields|A|M|uv+conda|Finish WIP: base `CONDA_EXE` + `-p sys.prefix`; no grep/sed pipelines|
|42|cache insensitive to arg order|A|S|uv+conda|Key = installer + normalized parsed kwargs; also fix the cache-lookup bug|
|32|conda-forge release|B|S|uv+conda|Decide who owns a feedstock; grayskull recipe -> staged-recipes|
|30|install via conda|A|L|uv+conda|Finish WIP: spec translation, is_installed, stdout parsing, project semantics, docs|
|27|pure Python implementation|B|L|non-notebook, restarts|Pick a mechanism (re-exec `__main__` / `davos run` / import hook)|
|13|installer-version-dependent args|B (recommend close)|S|uv+conda|Decide strict parsing vs pass-through of unknown args|
|12|parse imported modules for smuggle|C (after #27)|M|non-notebook|Comes almost free if #27 uses an import-hook loader|

## Cross-cutting findings in the current code (WIP and HEAD)

Several issues depend on these, so they come first.

1. **`davos/core/installers/` is not used by the core code.** No module outside `davos/core/installers/` imports it (`grep -rn "davos.core.installers"`). `Onion` in `core.py` has its own `if installer == "pip"/"uv"/"conda"` branches (`core.py` 456-468, 576-600). So the Windows-aware logic in `installers/pip.py` (bin vs Scripts) that the 2026-01-06 notes mention has no effect. Also, `installers/__init__.py:26` has `_INSTALLER_REGISTRY: dict[str, type[Installer]] = {...}` and `def register_installer(cls: type[Installer])`. Both are evaluated at runtime, so on Python 3.6-3.8 they raise `TypeError: 'type' object is not subscriptable`, which conflicts with `setup.cfg: python_requires = >=3.6`. Decision: wire the core code to the abstraction, or delete it.
2. **conda/mamba installs crash after they succeed.** `smuggle()` calls `get_previously_imported_pkgs(installer_stdout, onion.installer)`, and that function does `if installer == "conda": raise NotImplementedError("conda-install stdout parsing is not yet implemented")` (`core.py` 233-234). For `mamba` it quietly applies the pip regex, which returns nothing.
3. **conda version specs crash `is_installed`.** A conda spec such as `numpy=1.2` gives `version_spec = "=1.2"`. Then `installed_version in SpecifierSet(self.version_spec)` raises `InvalidSpecifier: Invalid specifier: '=1.2'` (I confirmed this with `packaging` locally). That line is outside the `try` (which only catches `InvalidRequirement`).
4. **The uv path ignores projects and possibly the kernel interpreter.** `install_cmd` returns `f"{install_exe} pip install --system {args}"`. `--system` targets the first Python on PATH, not necessarily `sys.executable`. It also ignores `config.project`, which is on by default in Jupyter (`use_default_project`). The fix is `--python sys.executable`, plus `--target <project site-packages>` (or `--prefix`) when a project is active.
5. **uv output isn't parsed for reloads.** I ran `uv pip install six` locally: stdout was empty, and stderr was `Resolved 1 package ... Installed 1 package ... + six==1.17.0`. The pip regex expects `Successfully installed ...`, so it never matches. Previously imported packages therefore aren't reloaded and no restart prompt appears. This matters for the kernel-restart theme.
6. **The cache fast path never hits (pre-existing at HEAD 0608a40).** `smuggle()` stores `config.smuggled[pkg_name] = onion.cache_key` (`core.py` 1316). But `is_installed` checks `if self.args_str == config._smuggled.get(self.cache_key)` (`core.py` 616). It looks up by cache_key instead of by package name, and compares against args_str instead of cache_key. It should be `config._smuggled.get(self.import_name) == self.cache_key`. See #42.
7. **Reload detection depends on `top_level.txt`.** `get_previously_imported_pkgs` reads `dist.read_text("top_level.txt")`. Many modern wheels (hatchling, flit, maturin) don't ship that file, and the fallback treats the install name as the import name. `importlib.metadata.packages_distributions()` (3.10+, or the `importlib_metadata` backport) is more robust. This matters for the kernel-restart theme.
8. **VS Code detection could misfire.** `config.py:199` and `project.py:647` key on `VSCODE_PID`. VS Code sets that for every process started from its integrated terminal, so `jupyter lab` launched from a VS Code terminal would be detected as VSCode. VS Code also injects `__vsc_ipynb_file__` into the user namespace, which is a more specific signal. I haven't verified this in a live session.
9. Much of the WIP diff (1497+/913-) is a quote-style reformat (`'` -> `"`). That makes the substantive changes hard to review, so consider splitting it into its own commit.

## Colab

- No open or closed GitHub issue reports Colab breaking (`gh search issues --repo ContextLab/davos colab`; the latest Colab-related issues are from 2021). The only Colab-specific tracking is spec User Story 6 / FR-015-016 in `specs/001-uv-conda-platform-support/spec.md`, and tasks T072, T074, T075, T077 are still pending per `notes/session-2026-01-06-platform-support.md`.
- Current Colab code: detection is `"google.colab" in str(self._ipython_shell)`; pip is the hard-coded `/usr/local/bin/pip`; `prompt_restart_rerun_buttons` uses `_display_mimetype("application/vnd.colab-display-data+json", {'pip_warning': ...})`; `auto_rerun` raises NotImplementedError. **I don't know whether davos currently works on Colab**, because verifying needs a live Colab run. Things to check there: the IPython version and the `IPython.core.display._display_mimetype` private import; whether `/usr/local/bin/pip` still exists; whether Colab now uses uv internally; and the Python 3.12+ runtime against the 3.6-3.11 test matrix.
- I'd recommend opening a dedicated "modern Colab" issue once someone has done a live run. None of the open issues covers it.

## Per-issue detail

### #117 create a readthedocs page (A, M)
- Ask (SoftwareX reviewer, quoted by jeremymanning): "I suggest creating a documentation website using an option like Sphinx and ReadTheDocs.org ... separate pages that could split out things like user guide, FAQ, implementation details, and grammar specifications. For the README file, I suggest just having a brief introduction and a quick example".
- Comments: none.
- Code status: docstrings are already numpydoc. There's no `docs/` and no `.readthedocs.yaml`.
- Plan: `docs/` with Sphinx + `numpydoc` + `sphinx.ext.autodoc` (stubs exist, so autodoc works) + `myst-parser` so the README sections can be reused. Pages: Quickstart, User guide (smuggle + onion comments per installer: pip/uv/conda), Projects, Config reference, Environments (Jupyter/Lab/Colab/VS Code/PyCharm/Windows), Grammar (BNF + regex), FAQ, API. Add `.readthedocs.yaml` and a `docs` extra; build docs in CI with `-W`. Any "positions/FAQ" prose needs maintainer sign-off.
- Overlap: it's where the 0.3.0 uv/conda/Colab/script docs would live.

### #116 improve user-friendliness of README (A, S)
- Ask: "having a quick start section in the README and a user guide page that are focused only on the features that most users will need and moving the technical information to a separate page", and "the 'User guide' link in the TOC goes to a section on the smuggle statement, which starts with the grammar definition using BNF notation."
- Comments: none.
- Also stale: README says `installer ::= ("pip" | "conda")` (line 468), and lines 513/518 still say conda "will be added in v0.2". These need updating for uv/conda/mamba.
- Plan: do it together with #117. The README becomes pitch + install + 3-example quickstart + Colab badge + link to docs.

### #113 Add Windows support (A, L)
- Ask (seanpaulbradley): `import davos` -> "DavosError: Could not locate a 'pip' executable in the current Python environment." Their environment was Windows 10, VS Code, conda.
- Comments: paxtonfitzpatrick: "there are a bunch of internal path computations in Davos that currently aren't set up to handle either non-POSIX paths or differences in how Python installations on Windows are structured". jeremymanning suggested a VM or Windows Docker. The reporter "took a crack at this for an afternoon, trying to just add conditional statements for posix vs. nt OS, but didn't get very far."
- Code status: **the reported failure isn't fixed yet.** `config._find_default_pip_executable` checks `Path(sysconfig.get_path("scripts"), "pip")`, `Path(sys.prefix, "bin", "pip")` and so on, and none of them end in `.exe`. The WIP fix lives in the unused `installers/pip.py` (finding 1). Other POSIX-only spots:
  - `install_cmd` prefixes `PYTHONUSERBASE="..." pip ...`, which is POSIX shell env syntax and fails in cmd.exe.
  - `project.py:83` `SITE_PACKAGES_SUFFIX = ("lib", f"python{X}.{Y}", "site-packages")`. Windows' user scheme is `PythonXY/site-packages`.
  - `check_conda` runs `conda info --envs | grep -E ... | sed -E ...`.
  - The WIP `project.py:647` backslash normalization is a partial fix.
- Plan: use `sysconfig.get_path("purelib", f"{os.name}_user", vars={"userbase": project_dir})` for project site-packages. Find pip as `pip.exe` on nt, or more simply run `[sys.executable, "-m", "pip"]` everywhere. Pass env via the `env=` argument of subprocess instead of a shell prefix. Replace grep/sed with Python parsing of `conda info --json`. Add a GitHub Actions `windows-latest` job: at least an IPython-kernel (non-Selenium) smoke test with nbclient running a notebook.
- Overlap: uv+conda (installer path resolution).

### #105 CLI tool to "davos-enhance" a notebook (B, M)
- Ask (paxtonfitzpatrick): "`davos enhance path/to/notebook.ipynb`. The script then: adds a new cell at the top ... replaces all `import` statements with equivalent `smuggle` statements ... adds onion comments ... that specify the package versions installed in your environment". Options include `require_python()`, skip onions, copy vs in place, and set `davos.<foo>` options.
- Comments: jeremymanning: "Seems like a great idea! (But for a future release)".
- Code status: no CLI entry point in `setup.cfg`.
- Decision: is it in 0.3.0? It also needs import-name -> distribution-name mapping (`packages_distributions()`) and a policy for stdlib and local modules.
- Sketch: `[options.entry_points] console_scripts = davos = davos.cli:main`. Use nbformat to read cells. Use the `ast` module to locate `import`/`from` nodes, and rewrite only top-level statements on their own lines (the same constraint smuggle has). Map to distribution + `metadata.version()`, then write `# pip: dist==ver`. Use `--installer uv|pip` and `--in-place/-o`.
- Overlap: non-notebook (the CLI entry point infrastructure is shared with #27 `davos run`), and avoiding restarts (a generated "smuggle everything" first cell).

### #100 projects behaving like "classic" virtual environments (B, M)
- Ask: "an option (disabled by default) to treat a Davos project more like a 'complete' virtual environment -- i.e., include & provide all required packages on its own". The suggested API is "`davos.project.complete = True` ... or `Project('my-project', complete=True)`".
- Comments: none.
- Decisions: (a) persist the flag in the project dir (e.g., `.davos-project.json`) or keep it per session; (b) whether "complete" also removes the kernel's site-packages from `sys.path` (true isolation, risky for IPython's own deps) or only forces installs (`--ignore-installed`); (c) what uv/conda do (uv `--target` works naturally; conda can't install into a user base).
- Sketch: with the flag set, `Onion.is_installed` checks only `metadata.distributions(path=[project.site_packages_dir])`, and pip gets `--ignore-installed`. Persist it in a JSON file in the project dir.
- Overlap: uv+conda.

### #99 davos.configure as a context manager (A, S)
- Ask: "`with davos.configure(auto_rerun=True): smuggle numpy as np ...`" and "ensuring that they're reset afterward". The comment from paxtonfitzpatrick adds "`with davos.tmp_pip_executable('/path/to/pip'):`".
- Code status: `davos/__init__.py` `configure()` already builds an `old_values` dict and rolls back on failure. It returns None.
- Plan: have `configure` return a small `_ConfigContext(old_values)` with no-op `__enter__` and an `__exit__` that restores the old values in reverse order using `setattr(config, f"_{name}", old)` (the same bypass the code already uses). Give it an empty `__repr__`/`_repr_pretty_`, or have it return None when it isn't used as a context. Otherwise a bare `davos.configure(...)` as the last line of a cell would echo an object. That's a small decision. Also add the new WIP fields (`fallback_to_pip`, the installer default, etc.) to the `configure` signature and the `.pyi`. Tests: a notebook cell with smuggle inside `with` (indented smuggle is supported).

### #96 per-notebook requirements.txt (B, M)
- Ask (yarikoptic): "`davos.configure(requirements='requirements.txt')` and then `davos` would do the magic to ensure that all followup imports would happen from the environment which was configured according to that `requirements.txt`."
- Comments: paxtonfitzpatrick explained that smuggle and onions replace requirements.txt. yarikoptic: "that is what I was hoping to avoid -- to need modifying import statements" and suggested "shim the `import` functionality" (the duecredit injector). jeremymanning: "we were generally uncomfortable with the idea of 'replacing' or 'co-opting' an existing keyword". He also linked the chatify `process_notebooks.py` script.
- Key point: the project site-packages is already on `sys.path`. So installing a requirements file into the active project up front makes plain `import` work with no import shim.
- Decisions: API name and shape (`davos.smuggle_requirements(path)` vs a `configure` field); whether to also accept `pyproject.toml` deps / PEP 723 inline metadata; behavior when a requirement conflicts with an already-imported module (prompt a restart, as smuggle does).
- Sketch: run `pip install -r` (or `uv pip install -r`) into the project, parse the output for previously-imported packages, and reuse the reload/restart logic.
- Overlap: **avoiding kernel restarts**. Installing everything before the first import is the main way to avoid C-extension reload failures. It also overlaps non-notebook (scripts).

### #86 add --dry-run to unsupported options in README (A, S)
- Ask: "`--dry-run` was added in pip v22.2. Since the purpose of smuggling a package is to load it for immediate use, onion comments cannot contain `pip install` arguments that would cause the package to not actually be installed".
- Comments: none.
- Code status: the pip parser has no `--dry-run`, so `parse_args` -> "Unrecognized arguments" OnionArgumentError. That's the correct behavior, so only the docs are missing (README ~608-611 lists `-h/--help`, `-V/--version`). **But the WIP `conda_parser` explicitly accepts `--dry-run` and `--json`** (`parsers.py` ~829-837). That contradicts this rule, and `--json` would also break stdout parsing.
- Plan: add a README bullet, remove `--dry-run`/`--json` from the conda parser (or make them raise OnionArgumentError), and add a test cell.

### #55 conda support: refactor check_conda & helpers, conda config fields (A, M)
- Ask: "there usually isn't a separate `conda` executable, which means we'll need to implement this more like how IPython does so, by calling the base environment's `conda` executable and passing the particular environment's `--prefix`".
- Comments: jeremymanning: "seems reasonable...".
- Code status: `config` has `_conda_avail`, `_conda_envs_dirs`, `conda_env`, and the WIP adds `mamba_avail` and `_mamba_executable`. The WIP `install_cmd` uses `os.environ.get("CONDA_EXE") or "conda"` with `install -y -q {args}` but **no `-p sys.prefix`**, so it installs into whatever env conda considers active, not necessarily the kernel's. `check_conda` still uses grep/sed.
- Plan: `conda_exe = $CONDA_EXE or $MAMBA_EXE or which("conda")`; always add `-p sys.prefix` (or `-p config.conda_env_path`); replace the shell pipeline with `conda info --json` / `conda list --json`; decide what happens when a project is active (see #30). The design decision is already in the issue, so this is class A.
- Overlap: uv+conda.

### #42 cache values insensitive to argument order & short/long form (A, S)
- Ask: "ideally it would treat variations in argument order & short/long form as matches", e.g. `pip: -v foo==0.0.1` vs `pip: foo==0.0.1 -v` vs `pip: --verbose foo==0.0.1`.
- Comment (paxtonfitzpatrick): "it should also resolve relative paths so they're considered the same as absolute paths".
- Code status: `cache_key = f"{installer};{';'.join(args_str.split())}"`. The lookup is broken anyway (finding 6).
- Plan: build the key from the already-normalized argparse namespace: `installer` + `install_name` + `version_spec` + `sorted((k, v) for k, v in installer_kwargs.items())`, after `Path(...).resolve()` on path-valued options (`target`, `src`, local specs). Include `verbosity`, or drop it since it doesn't change what gets installed (a small decision). Fix the lookup to `config._smuggled.get(self.import_name) == self.cache_key`. Tests: the three equivalent onions above hit the cache.
- Overlap: uv+conda (the key must include the installer).

### #32 create release for conda? (B, S)
- Ask: "would be nice to also make `davos` `conda install`-able via the `conda-forge` channel".
- Comments: none.
- Decision: who maintains the feedstock (conda-forge needs a named maintainer, and every PyPI release gets an autotick PR to merge).
- Sketch: run `grayskull pypi davos`, edit to `noarch: python`, and open a PR to conda-forge/staged-recipes after the 0.3.0 PyPI release.
- Overlap: uv+conda (distribution only).

### #30 support installation via conda (A, L)
- Ask (checklist): "parser object analogous to the pip parser", "`Davos` method for conda installation", "[x] initial check for whether `conda` executable exists", "updating some examples in the docs".
- Comments: paxtonfitzpatrick: "The README at be1181609a00ad5169c39909db1dc2dc1c525b44 contains some conda-related text, examples, links, etc. that should be added back in when support is implemented", and "Code in `conda.cli.install` deals with actual installation of conda packages".
- Code status (WIP): the parser exists (`CondaOnionParser`), `_conda_install_package` exists, and `_resolve_installer` falls back conda -> mamba -> pip. Still missing or broken: findings 2 and 3; `-p` targeting (#55); conda channel/build syntax (`pkg=1.2=build`, `-c conda-forge`); `is_installed` for conda packages that aren't Python distributions; docs.
- Decision needed inside A: **conda + projects**. Conda can't install into the PYTHONUSERBASE project. Options: (a) ignore the project with a warning and install into the kernel env, (b) raise, (c) create a conda env per project. Recommend (a) for 0.3.0.
- Sketch: translate a conda spec to PEP 440 for `is_installed` (`=1.2` -> `==1.2.*`, `==1.2` -> `==1.2`), run `conda install --json` internally, and parse `actions.LINK`/`UNLINK` to get changed packages for the reload logic. Restore the README text from be11816.
- Overlap: uv+conda (the core of it).

### #27 add Pure (non-interactive) Python implementation (B, L)
- Ask: title only, no body. Label "pure Python".
- Comments: none.
- Code status: `config` sets `_environment = "Python"` when there's no `get_ipython`. `implementations/python.py` has a subprocess `run_shell_command`, but `_activate_helper` raises `NotImplementedError("davos does not yet support non-interactive Python environments")`.
- Decision (mechanism):
  - (a) `import davos` at the top of a script reads `__main__.__file__`, transforms its source with `parse_line`, execs it, and `sys.exit`s. That's simple, but the first module is parsed by Python before davos runs, so `smuggle` lines are a SyntaxError unless they sit after `import davos` in a separately compiled unit. In practice this needs (b) or (c).
  - (b) A `davos run script.py` / `python -m davos script.py` CLI that transforms and execs the file.
  - (c) A `# -*- coding: davos -*-` source codec registered via a `.pth` file.
  - (d) A `sys.meta_path` loader that transforms imported modules (this also gives #12).
  - Recommend (b) + (d).
  - Also decide whether to honor PEP 723 inline-script metadata (`# /// script`), which `uv run` already supports.
- For scripts, the "restart" for C-extension conflicts can be `os.execv(sys.executable, [sys.executable] + sys.argv)` after installing, which is a clean answer to the restart theme outside notebooks.
- Overlap: **non-notebook support** (this is the issue), and kernel restarts.

### #13 conditionally add installer args based on local installer version (B, recommend close)
- Ask: "it'd probably be nice in terms of 'least astonishment' for the Onion parser to support all args that the user's local pip/conda executable supports. On the other hand, it could potentially hurt code portability".
- Comments: none.
- Code status: the parsers are hand-maintained, and the WIP added `--break-system-packages`, `--config-settings`, `--root-user-action`, `--no-use-pep517`. Unknown args -> OnionArgumentError.
- Decision: keep strict whitelists (portable, current behavior) or pass unknown args through verbatim (`parse_known_args` extras appended to the command). With three installers now, maintaining version-gated arg tables is costly. Recommend closing as won't-do, or replacing it with "pass-through unknown args with a warning".
- Overlap: uv+conda.

### #12 parse imported modules for smuggle statements (C for 0.3.0)
- Ask: "some way for a user to notate that an imported (or smuggled, I guess) module should be parsed for any smuggle statements it may contain ... only apply at a depth of 1"; "because you can import pure Python modules from Jupyter/Colab notebooks, we'll want to make this work in IPython as well."
- Comments: none.
- Why C: it depends on #27's mechanism. If #27 uses a `meta_path` loader that applies `parse_line` to source, this becomes an opt-in (e.g., `davos.parse_imports = ["helpers"]` or a `# davos: parse` marker) of size M. Defer until #27's mechanism is chosen.
- Overlap: non-notebook.

## Theme -> issue map

- **uv + conda**: #30, #55, #32, #13, #42, #86, #100, #113 (installer paths); findings 1-5.
- **modern Colab**: no open issue covers it directly; see the Colab section. Tangential: #99, #96 (common Colab workflows).
- **avoiding kernel restarts for C-extensions**: #96 (preinstall everything before imports), #105 (generated up-front smuggle cell), #27 (re-exec for scripts); findings 5 and 7 (reload detection gaps).
- **non-notebook / plain scripts**: #27, #12, #105 (shared CLI entry point), #96 (PEP 723 / requirements).

## Suggested 0.3.0 order
1. Decide finding 1 (wire up or delete `installers/`), then fix findings 2-6.
2. #42 + cache bug, #86, #99 (quick wins).
3. #55 -> #30 (conda), the uv project targeting.
4. #113 Windows with CI.
5. #96 (decision) to help with restarts; #27 (decision) for scripts.
6. #116/#117 docs last, so they describe the final behavior.
