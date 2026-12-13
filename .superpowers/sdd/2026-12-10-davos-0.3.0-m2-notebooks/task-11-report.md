# Task 11 report
Implemented: plain `__all__ = [...]` in all stubs; stubtest over whole package in CI lint (`--allowlist stubtest-allowlist.txt`); allowlist is empty (header comment only) since no name is runtime-conditional.
RED: stubtest first failed with "not checking stubs due to mypy build errors" (parsers.pyi override errors), then 17 errors (davos.__all__ mismatch, missing re-exports, ConfigProxyModule metaclass/__class__, stub-only public aliases "not present at runtime", `_smuggle_subexprs` not a type, parse_args default, DotDict.__delattr__ positional-only). GREEN: `Success: no issues found in 29 modules`.
Drift (all fixed, none allowlisted): stubs for davos/__init__ (re-exports, ConfigProxyModule(ModuleType), no stub-only __class__), helper types renamed with underscore, regexps dict, DotDict, parsers overrides, transform private dropped. Code fix: OnionParser.parse_args(args=None) uses sys.argv[1:] like argparse.
Gate: pytest 678 passed, 27 skipped (no colab-kernel/chromium locally; earlier tasks' 700/5 used them); mypy Success; pylint 0; stubtest Success; actionlint OK; system pip freeze identical.
Files: 11 stubs + davos/core/transform.pyi, davos/core/parsers.py, .github/workflows/ci-tests.yml, stubtest-allowlist.txt, notes/2026-12-10-m2-progress.md.
CI run 49051257493 failed on lint (DotDict positional-only, fixed) and a port-race flake in tests/engine/helpers.py (retry added); rerun below.
CI rerun: run 49055057585 (76dd115) green, 27/27.
