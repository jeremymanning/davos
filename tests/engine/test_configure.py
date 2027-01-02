"""`davos.configure()` that fails: everything is as it was, also what the fields' setters change elsewhere."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import pytest

from .helpers import run_in_kernel, run_in_kernel_with_input

# `state()`: every field, and everything that setting one can change
STATE = """
import davos, inspect, json, os, sys, warnings
from davos.core.exceptions import DavosConfigError, DavosError

FIELDS = list(inspect.signature(davos.configure).parameters)
shell = davos.config.ipython_shell

def state():
    config, project = davos.config, davos.config.project
    found = {name: repr(getattr(config, name)) for name in FIELDS}
    found |= {
        'explicit': config.pip_executable_explicit, 'consent': config._outside_project_consent,
        'same project': id(project), 'in use': project and project._active, 'added': project and list(project._added_paths),
        'sys.path': list(sys.path), 'sys.meta_path': [getattr(finder, '__name__', type(finder).__name__) for finder in sys.meta_path],
        'children': [os.environ.get(name) for name in ('PYTHONPATH', 'DAVOS_CHILD_PROJECT')],
    }
    if shell is not None:
        found['parser'] = [id(transformer) for transformer in shell.input_transformers_post]
        found['smuggle'] = id(shell.user_ns['smuggle']) if 'smuggle' in shell.user_ns else None
    return found

def changed(before):
    return sorted(name for name, value in state().items() if value != before[name])

def attempt(**kwargs):
    before = state()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        try:
            davos.configure(**kwargs)
        except DavosError as e:
            error = [type(e).__name__, getattr(e, 'field', None)]
        else:
            error = None
    return [error, changed(before), [str(w.message) for w in caught]]
"""

# a valid value that differs from the one in each start state, and an invalid one
PAIRS = """
pip = sys.executable  # (any file will do: it is never run)
VALID = {'active': (False, True), 'allow_outside_project': (True, False), 'auto_rerun': (True, False),
         'bubbles': (False, True), 'confirm_install': (True, False), 'noninteractive': (True, False),
         'pip_executable': (pip, os.__file__), 'project': ('second', 'first'), 'restart_timeout': (5, 6),
         'suppress_stdout': (True, False)}
INVALID = dict.fromkeys(FIELDS, 'bad') | {'pip_executable': '/no/such/file', 'project': 3}
assert list(VALID) == FIELDS

def all_pairs(start):
    out = {}
    for field in FIELDS:
        for invalid in FIELDS:
            if field != invalid:
                out[f'{field}, {invalid}'] = attempt(**{field: VALID[field][start], invalid: INVALID[invalid]})
    everything = {name: values[start] for name, values in VALID.items()}
    if start == 0:
        everything['confirm_install'] = False  # (not both)
    for invalid in FIELDS:
        out[f'all, {invalid}'] = attempt(**everything | {invalid: INVALID[invalid]})
    return out
"""


def test_a_failed_configure_changes_nothing(nb_env):  # R30-F4
    """Every field with a valid new value, next to every other with an invalid one, from two start states."""
    out = run_in_kernel([STATE + PAIRS, """
for name in ('first', 'second'):
    davos.Project(name).ensure_env()
davos.project = 'first'
# (where a user's own entry and parser are is part of the state)
sys.path.insert(0, '/the/users/own')
shell.input_transformers_post.append(lambda lines: lines)
out = {'defaults': all_pairs(0)}
davos.configure(**{name: values[0] for name, values in VALID.items() if name != 'confirm_install'})
smuggle = 'the user\\'s own'
out['changed'] = all_pairs(1)
# the one that changes back what another field's setter changed
davos.configure(noninteractive=False, confirm_install=True)
out['confirm'] = attempt(noninteractive=True, suppress_stdout='bad')
print(json.dumps(out))
"""], nb_env, timeout=300)
    found = json.loads(out.splitlines()[-1])
    for start in ("defaults", "changed"):
        assert len(found[start]) == 10 * 9 + 10
        for case, (error, changed, warned) in found[start].items():
            assert (error, changed, warned) == (["DavosConfigError", case.split(", ")[1]], [], []), (start, case)
    error, changed, warned = found["confirm"]
    assert (error, changed) == (["DavosConfigError", "suppress_stdout"], [])
    assert warned == ["noninteractive mode enabled, setting `confirm_install = False`"]  # (shown before it failed)


def _last(stdout: str) -> Any:
    return json.loads(stdout.splitlines()[-1])


def test_configure_that_cant_ask_for_consent_keeps_the_project(run_script):  # R30-F4
    """Turning Projects off is the one assignment that can fail after it was made (here: its warning is an error)."""
    r = run_script(STATE + """
davos.project = 'first'
davos.project.ensure_env()
sys.path.insert(0, '/the/users/own')
before = state()
with warnings.catch_warnings():
    warnings.simplefilter('error')
    try:
        davos.configure(active=False, project=None)
    except Warning as e:
        error = type(e).__name__, str(e.__context__)
print(json.dumps([error, changed(before)]))
""")
    assert r.returncode == 0, r.stderr
    assert _last(r.stdout) == [["OutsideProjectWarning", "None"], []]


def test_configure_interrupted_at_the_prompt_keeps_the_project(nb_env):  # R30-F4
    """The kernel is interrupted at "Continue? [y/N]"."""
    out, prompts = run_in_kernel_with_input([STATE, """
davos.project = 'first'
davos.project.ensure_env()
before = state()
try:
    davos.configure(active=False, project=None)
except KeyboardInterrupt:
    print(json.dumps(['interrupted', changed(before)]))
"""], nb_env, [KeyboardInterrupt])
    assert [prompt.split() for prompt in prompts] == [["Continue?", "[y/N]"]]
    assert _last(out) == ["interrupted", []]


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs permissions that bind")
def test_the_first_error_is_shown_if_the_project_cant_be_used_again(run_script):  # R30-F4
    """Undoing fails for real: the folder with the Project's Python can't be read any more."""
    r = run_script(STATE + """
davos.project = 'first'
project = davos.project
project.ensure_env()
project.python.parent.chmod(0)
try:
    try:
        project.env_exists()
        unreadable = None
    except OSError as e:
        unreadable = type(e).__name__
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        try:
            davos.configure(bubbles=False, project=None)
        except Warning as e:
            error = type(e).__name__, str(e.__context__)
finally:
    project.python.parent.chmod(0o755)
print(json.dumps([unreadable, error, davos.project is project, davos.bubbles]))
""")
    assert r.returncode == 0, r.stderr
    unreadable, *rest = _last(r.stdout)
    # (from Python 3.14, `Path.is_file()` is false instead: then the Project only isn't on `sys.path`)
    assert unreadable == ("PermissionError" if sys.version_info < (3, 14) else None)
    assert rest == [["OutsideProjectWarning", "None"], True, True]


def test_configure_sets_everything(nb_env):
    """What is valid is still set, each field as on its own."""
    out = run_in_kernel([STATE + PAIRS, """
davos.Project('second').ensure_env()
davos.configure(**{name: values[0] for name, values in VALID.items() if name != 'confirm_install'})
found = state()
print(json.dumps([{name: found[name] for name in FIELDS}, found['explicit'], found['in use'], 'smuggle' in globals(),
                  sys.path[0] == str(davos.project.site_packages_dir)]))
"""], nb_env)
    fields, explicit, in_use, smuggle, on_path = _last(out)
    assert fields == {
        "active": "False", "allow_outside_project": "True", "auto_rerun": "True", "bubbles": "False",
        "confirm_install": "False", "noninteractive": "True", "pip_executable": repr(os.path.realpath(sys.executable)),
        "project": "Project('second')", "restart_timeout": "5.0", "suppress_stdout": "True",
    }
    assert explicit and in_use and on_path and not smuggle
