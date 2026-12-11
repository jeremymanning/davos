"""
Pin a Colab-like environment to Google Colab's published runtime.

googlecolab/backend-info publishes what the hosted Colab runtime has
installed: `os-info.txt` (the Python version, among others) and
`pip-freeze.txt` (`python3 -m pip freeze`). This script reads both at
one backend-info commit and writes, next to itself (or into
`--out-dir`):

- `colab-pins.txt`: the pip freeze without comment lines and without
  `name @ url` lines (those point at files only Colab's build has),
  for use as a constraints file (`-c`);
- `colab-runtime.json`: `{"backend_info_sha", "python",
  "colabtools_sha", "undeclared"}`, where `colabtools_sha` is the
  newest googlecolab/colabtools commit not after the backend-info
  commit (Colab builds google-colab from colabtools; its freeze line is
  a local file URL) and `undeclared` lists packages google.colab
  imports without declaring them.

Usage: python make_pins.py [--ref SHA] [--out-dir DIR]

Without `--ref`, the newest backend-info commit is used. GitHub's API
is called with the token in `GITHUB_TOKEN`, if set. Only public data
is read. This file is run as a script; it imports nothing from the
test suite.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

BACKEND_INFO = "googlecolab/backend-info"
COLABTOOLS = "googlecolab/colabtools"
# imported by google.colab but not in its install requirements (E11)
UNDECLARED = ["anywidget", "pillow", "httplib2"]
HERE = Path(__file__).resolve().parent


def _get(url: str, api: bool) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "davos-make-pins"})
    token = os.environ.get("GITHUB_TOKEN")
    if api:
        request.add_header("Accept", "application/vnd.github+json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=60) as response:
        return bytes(response.read())


def _api(path: str) -> object:
    return json.loads(_get(f"https://api.github.com/{path}", api=True))


def _raw(repo: str, sha: str, name: str) -> str:
    return _get(f"https://raw.githubusercontent.com/{repo}/{sha}/{name}", api=False).decode("utf-8")


def resolve_commit(repo: str, ref: str) -> tuple[str, str]:
    """The full sha and committer date (ISO 8601) of `ref` in `repo`."""
    commit = _api(f"repos/{repo}/commits/{urllib.parse.quote(ref, safe='')}")
    assert isinstance(commit, dict), commit
    return str(commit["sha"]), str(commit["commit"]["committer"]["date"])


def colabtools_at(date: str) -> str:
    """The newest colabtools commit (on its default branch) not after `date`."""
    query = urllib.parse.urlencode({"until": date, "per_page": 1})
    commits = _api(f"repos/{COLABTOOLS}/commits?{query}")
    if not isinstance(commits, list) or not commits:
        raise SystemExit(f"no {COLABTOOLS} commit at or before {date}")
    return str(commits[0]["sha"])


def python_version(os_info: str) -> str:
    """The `Python X.Y.Z` version in backend-info's os-info.txt."""
    match = re.search(r"^Python (\d+\.\d+\.\d+)\s*$", os_info, re.MULTILINE)
    if match is None:
        raise SystemExit("os-info.txt has no 'Python X.Y.Z' line")
    return match.group(1)


def pins(freeze: str) -> str:
    """`freeze` without blank lines, comments and `name @ url` lines."""
    kept = [
        line.strip() for line in freeze.splitlines()
        if line.strip() and not line.lstrip().startswith("#") and " @ " not in line
    ]
    return "\n".join(kept) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--ref", default="HEAD", help="backend-info commit (default: the newest)")
    parser.add_argument("--out-dir", type=Path, default=HERE, help="where to write the two files")
    args = parser.parse_args(argv)

    sha, date = resolve_commit(BACKEND_INFO, args.ref)
    runtime = {
        "backend_info_sha": sha,
        "python": python_version(_raw(BACKEND_INFO, sha, "os-info.txt")),
        "colabtools_sha": colabtools_at(date),
        "undeclared": UNDECLARED,
    }
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "colab-pins.txt").write_text(pins(_raw(BACKEND_INFO, sha, "pip-freeze.txt")), encoding="utf-8")
    (out_dir / "colab-runtime.json").write_text(json.dumps(runtime, indent=2) + "\n", encoding="utf-8")
    print(f"backend-info {sha} ({date}): Python {runtime['python']}, colabtools {runtime['colabtools_sha']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
