"""
Install the `colab` kernelspec: a Colab-like kernel.

The kernel runs `PYTHON -m ipykernel_launcher` with Colab's kernel
class, `google.colab._kernel.Kernel`, the way the hosted Colab runtime
starts its kernels; `PYTHON` must have google-colab installed (see
`make_pins.py` and the `colab-like` CI job).

Usage: python install_kernel.py --python PATH [--prefix PREFIX]

The spec is written to `<PREFIX>/share/jupyter/kernels/colab`. The
default `PREFIX` is `sys.prefix` of the interpreter running this
script (on CI that is the Colab-like environment itself). Elsewhere,
pass a scratch `--prefix` and point `JUPYTER_PATH` at
`<PREFIX>/share/jupyter`, so nothing is written into another
environment. This file is run as a script; it imports nothing from the
test suite.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

KERNEL_NAME = "colab"


def kernel_spec(python: str) -> dict[str, object]:
    """The kernel.json contents for a Colab-like kernel run by `python`."""
    return {
        "argv": [
            python, "-m", "ipykernel_launcher", "-f", "{connection_file}",
            "--IPKernelApp.kernel_class=google.colab._kernel.Kernel",
        ],
        "display_name": "Colab-like (google.colab kernel)",
        "language": "python",
        "metadata": {"debugger": False},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--python", required=True, help="interpreter of the Colab-like environment")
    parser.add_argument("--prefix", default=sys.prefix, help="install prefix (default: sys.prefix)")
    args = parser.parse_args(argv)

    python = Path(args.python)
    if not python.is_file():
        raise SystemExit(f"--python {python}: no such file")
    # absolute, but not symlink-resolved: a venv's bin/python is a symlink
    # whose target is outside the venv
    python = python.absolute()
    spec_dir = Path(args.prefix).absolute() / "share" / "jupyter" / "kernels" / KERNEL_NAME
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "kernel.json").write_text(json.dumps(kernel_spec(str(python)), indent=1) + "\n", encoding="utf-8")
    print(f"installed kernelspec {KERNEL_NAME!r} in {spec_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
