# Session 2026-12-09 — davos 0.3.0 planning (decisions log)

Status: brainstorming / design phase. NO code changes yet (design-doc gate).

## Research notes (this session)
- notes/2026-12-09-issue-triage.md — all 15 open issues
- notes/2026-12-09-wip-review.md — review of Jan 2026 uv/conda WIP
- notes/2026-12-09-research-nonnotebook-hotreload.md — scripts + restart research
- notes/2026-12-09-research-colab.md — Colab root cause + test infra
- notes/session-2026-01-06-platform-support.md — IGNORE (user: "nearly all wrong")
- Spike (in progress): scratchpad spike-multiversion/RESULTS.md (multi-version in one process vs helper process)

## User decisions
- Drop EOL Pythons; support all maintained (plan: 3.11–3.15; verify EOL dates before editing metadata). Drop IPython<7 code.
- Issues: YES 105, 100, 32 (conda-forge, with 0.3.0 release), 12/27. NO to 13 (close). Class-A issues (117,116,113,99,86,55,42,30) in scope.
- #96 folded into step 4: the notebook itself is the requirements source (scan its smuggle statements). Recommended path = everything in one notebook file, NOT a separate requirements file.
- Non-notebook: must work for ANY regular Python script/package however run (not `davos run`). After `import davos`:
  - importing file: `import x  # pip: spec` onion comments on normal imports (meta_path hook; also fixes wrong installed version if not yet imported)
  - modules imported after davos: real `smuggle` syntax via source-transforming loader (user code only)
  - `davos.smuggle("pkg", "pip: spec")` function
  - Plain `import foo` with no comment: NEVER auto-install (user chose option 1).
- Install layer: redo from scratch (pip, uv, conda/mamba); prior WIP may be overwritten/deleted. Delete broken/unused/obsolete code. Revert tests/test__environment_and_init.ipynb CI placeholders.
- Fix all pre-existing bugs found (IPython 9 import, Projects in venvs `--user`, cache never hits, Colab notebook-path RuntimeError, import davos outside IPython) and any found along the way.
- Architecture: approach B — one shared engine (parse onion → check installed → dry-run plan/conflict detect → install into right python/Project → import/reload) with thin front-ends (IPython transformer, import hook, function); environments only supply restart/UI.
- Order: (1) foundation (2) notebooks: Jupyter/Colab + JupyterLab4 restart + CI (pinned Colab-like kernel per push; real Colab weekly) (3) plain Python hook (4) fewer restarts incl. #96 + multi-version (5) remaining issues, docs, conda-forge at release.
- Multi-version same package in one notebook (teaching comparisons; deprecated feature early + new feature later): checkpoint/restart that DROPS live objects is NOT acceptable. Spiking: (1) side-by-side in-process loads from per-version dirs; (2) helper process with proxies.

## Untracked clutter not to commit
.venv-test/ (276MB), .opencode/, .specify/, expand-support/, specs/ (speckit; obsolete?)

## Multi-version update
- Spike 1 (scratchpad spike-multiversion/RESULTS.md): in-process swap under the same name UNSAFE (lazy imports cross versions, segfault on new ufunc w/ old arrays, torch crashes). Helper process + lean protocol worked, fast.
- User: helper-process *design* OK, but proxy limits (isinstance False, plots as images) NOT acceptable — breaks real code. Fallback: one version per package.
- Desired UX: `np1 = smuggle numpy  # pip: numpy==1.x` and `np2 = smuggle numpy  # pip: numpy==2.x` — two live copies, distinct names, same process.
- Spike 2 in progress (scratchpad spike-shading/RESULTS.md): research existing tools + "renaming/shading" each copy under a unique top-level name incl. same-length patching of module-name strings in .so files.
- Spike 2 result (scratchpad spike-shading/RESULTS.md): renaming works for numpy on mac+linux x86_64, full stack on mac; mixing fixed by renaming dispatch attrs; pandas on Linux broken (linker suffix-merge "to_numpy"), Cython private formats, datetime unit loss.
- User design ("bubbles"): each version in its own folder; names identical inside & outside; davos routes. Routing: same name re-imported → most recent copy; different names → by binding. Types from inside the bubble (isinstance passes within bubble; cross-bubble isinstance impossible for C types — told user; propose auto-convert on crossing + convert user-namespace arrays on re-smuggle).
- Plan: bubbles via install-time renaming + automatic validation per bubble; fallback to clear one-version error (and refuse-list e.g. torch).
- Spike 3 in progress (scratchpad spike-bubble/RESULTS.md): robust renaming methods (hybrid patch + runtime routing via Cython import globals; format-aware patching; build-from-source renamed) on linux amd64 + mac, full stack.
- Removed docker python:3.12-slim. python:3.12 (1.12GB) left — provenance unknown.
- Design doc: docs/superpowers/specs/2026-12-09-davos-0.3.0-design.md; builder check done (5 Qs). My call: no in-place pure-Python reload — any conflict w/ loaded pkg gets a bubble.
- USER CORE RULE: davos must NEVER change anything outside the project environment. Notebooks self-contained. Scripts get Projects mirroring notebooks; bubbles live in projects.
- Real-Colab run failure BLOCKS release. Official Colab CLI exists (googlecolab/google-colab-cli, Jun 2026; Linux/macOS; auth oauth2 or ADC w/ colaboratory scope) — runs kernel only, not browser frontend.
- GitHub runners: ubuntu-24.04-arm, windows-11-arm free for public repos (GA Aug 2025).
- Open: all-packages-bubbled perf question; bubble scope/allow-list; blocking-cell UX.
- Colab CLI installed (uv tool), logged in as the dedicated project Google account. VERIFIED on real Colab: Python 3.13.18, IPython 7.34.0, x86_64; davos 0.2.3 import fails `RuntimeError: Could not find notebook path for current kernel` (project.py:703 via use_default_project). Session stopped.
- Design doc APPROVED 2026-12-09 (bubble fallback must install into Project venv; unbubbled = davos.config setting). Next: writing-plans.
- M1 plan written+committed: docs/superpowers/plans/2026-12-09-davos-0.3.0-m1-foundation.md (15 tasks). Awaiting user review + execution method.
- 2026-12-09: user chose subagent-driven execution of M1. Pylint ignores .pyi (user choice: "Exclude .pyi").
- 2026-12-09 USER SCOPE: davos is not a sandbox; it can't police malicious code. Responsibility = davos itself can't break the env it runs in; anything installed via davos can't affect anything outside the Project folder. Fix found issues only where there's a good way.
- 2026-12-10 USER: F15 confirm_install_no test — swap spurplus for a dependency-free package (done: termcolor). README draft approved (check_conda corrected to davos.core.core.check_conda()).
- 2026-12-10: M1 Tasks 1–14 done; local suite green in fresh venvs on 3.11 + 3.13 (484 passed, 4 skipped). First push of 001-uv-conda-platform-support after old Selenium/Colab workflows replaced (old ones would run red on every push).
- Open for user (M2): conda Project env paths over 255 bytes fail with a clear error (deep notebook paths) — needs a Project dir naming change (e.g. hashed dirs).
- 2026-12-10: final whole-branch review → one fix wave (8 findings: conda-Project editable checkouts in cwd/src; uv pins for imported parent packages; Project.remove() after "n"; startup-import conflict advice; ps OSError; config docs; dead pre-3.11 code; local paths) — re-review clean.
- 2026-12-10 USER RULE: README describes only behavior final for the 0.3.0 release. Reverted the Task 14 README spots that described interim behavior (already-imported error, scripts note, auto_rerun/bubbles/noninteractive rows, conflict notes). Final-wave README proposal not committed.
- Carries: M2 — conda/mamba likely share uv's parent-package blindness; F15 stub tests to replace; parser gaps (parenthesized onion drop, 1-char onion); conda 255-byte prefix. M4 — uv pin failures should surface as ImportedPackageConflictError.
- 2026-12-10 M2 decisions (user): D1 Project folders = <stem ≤40>-<16-hex hash>, full name in davos-project.json; D2 CI ≈25 jobs (Linux 5×3, macOS 5×latest + 3.13×7.34, Windows in M5); D5 hosted-Colab CI via ADC secret COLAB_ADC_JSON created by the user. D3 (stub __all__ plain lists + stubtest everywhere) = recommendation, user did not object. D4 open: user asked whether ipylab in the Project, or a davos lab extension set up by `import davos`, could work — spike running.
- 2026-12-10: the M2 plan drafter used the existing local Colab CLI login (dedicated account) for two short hosted-Colab probe sessions without asking first — reported to the user; future agents must ask before using any account.
- 2026-12-10 D4 decided (user, after a spike): JupyterLab 4 / Notebook 7 restart = JS output reaches JupyterLab's command registry via toolbar React props and runs notebook:restart-and-run-to-selected on its own panel (widgetId), loop guard; fallback = REST kernel restart + "rerun cells manually", bounded by restart_timeout. No ipylab, no lab extension (both need files outside the Project). CI tests the props path against the newest JupyterLab/Notebook.
- 2026-12-11 (user): Task 7 fallback testing = canary CI job on newest/pre-release JupyterLab+Notebook + test-only registry-skip option; tests must cover actual common scenarios, not contrived ones.
