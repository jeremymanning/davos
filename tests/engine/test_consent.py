"""Projects off requires consent (B11)."""

from __future__ import annotations

import os
import sys

import pytest

from .helpers import run_with_pty

OFF = (
    "import davos\ndavos.project = None\nimport davos.core.consent as c\n"
    "c.ensure_outside_project_allowed()\nprint('ALLOWED')"
)


def test_noninteractive_refuses(scratch_venv, run_script):
    r = run_script(OFF, python=scratch_venv)
    assert r.returncode != 0 and "OutsideProjectWarning" in r.stderr
    assert "OutsideProjectError" in r.stderr and "DAVOS_ALLOW_OUTSIDE_PROJECT=1" in r.stderr


@pytest.mark.parametrize(
    "env, pre",
    [
        ({"DAVOS_ALLOW_OUTSIDE_PROJECT": "1"}, ""),
        ({}, "import davos\ndavos.config.allow_outside_project = True\n"),
    ],
)
def test_opt_in_preanswers_yes(scratch_venv, run_script, env, pre):
    r = run_script(pre + OFF, python=scratch_venv, env=env)
    assert r.returncode == 0 and r.stdout.strip().endswith("ALLOWED") and "OutsideProjectWarning" not in r.stderr


@pytest.mark.skipif(os.name == "nt", reason="pty is POSIX-only")
@pytest.mark.parametrize("answer, allowed", [("y\n", True), ("\n", False)])
def test_interactive_prompt(scratch_venv, tmp_path, answer, allowed):
    out = run_with_pty([scratch_venv, "-c", OFF], answer, env={"DAVOS_HOME": str(tmp_path)})
    assert "Continue?" in out and "[y/N]" in out
    assert ("ALLOWED" in out) is allowed


@pytest.mark.skipif(os.name == "nt", reason="pty is POSIX-only")
def test_run_with_pty_returns_output_when_no_prompt_appears():
    out = run_with_pty([sys.executable, "-c", "print('no prompt here')"], "y\n", env={}, timeout=30)
    assert "no prompt here" in out


def test_setting_a_project_again_clears_stored_consent(scratch_venv, run_script):
    code = (
        "import davos\n"
        "davos.project = None\n"
        "assert davos.config._outside_project_consent is False\n"
        "davos.use_default_project()\n"
        "assert davos.config._outside_project_consent is None\n"
        "print('CLEARED')"
    )
    r = run_script(code, python=scratch_venv)
    assert r.returncode == 0 and "CLEARED" in r.stdout, r.stderr


@pytest.mark.parametrize("value", ["0", "false", "no", ""])
def test_env_values_that_do_not_opt_in(scratch_venv, run_script, value):
    r = run_script(OFF, python=scratch_venv, env={"DAVOS_ALLOW_OUTSIDE_PROJECT": value})
    assert r.returncode != 0 and "OutsideProjectWarning" in r.stderr and "OutsideProjectError" in r.stderr


@pytest.mark.parametrize("line", ["davos.project = None", "davos.config.project = None"])
def test_warning_points_at_the_users_line(scratch_venv, run_script, tmp_path, line):
    r = run_script(f"import davos\n{line}\n", python=scratch_venv)
    assert f"script.py:2: OutsideProjectWarning" in r.stderr, r.stderr
