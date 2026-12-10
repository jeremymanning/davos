"""
Environment-specific implementations of `davos` functionality.

This module dynamically imports and defines functions based on the
environment into which `davos` is imported. Some `davos` functionality
requires (often quite drastically) different implementations depending
on certain properties of the importing environment (e.g., "regular"
Python vs IPython, the IPython notebook front-end, etc.). To deal with
this, environment-dependent parts of core features and behaviors (in the
`davos.core` subpackage) are isolated and abstracted as "helper
functions". Multiple, interchangeable implementations of each helper
function are organized into per-environment modules within the
`davos.implementations` subpackage. At runtime, this module selectively
imports a single version of each helper function based on the global
Python environment. `davos.core` modules can then access the correct
implementation of each helper function regardless of the environment by
importing it from the top-level `davos.implementations` module. This
also allows individual `davos.implementations` modules to import
packages that aren't guaranteed to be installed outside certain
environments (e.g., `google`, `ipykernel`) without requiring them as
dependencies of the overall `davos` package.

The importing environment is determined by the value of the
`environment` field of the global `DavosConfig` instance, so it's
important that:
    1. the global `davos.config` object is instantiated before this
       module is imported
    2. the top-level namespace of `davos.core.config` does not import
       this module or any others that do so, recursively.
    3. any modules imported by this module that in turn rely on
       implementation-specific functions are loaded *after* those
       functions are defined, here.
"""


__all__ = [
    'auto_restart_rerun',
    'full_parser',
    'generate_parser_func',
    'prompt_restart_rerun_buttons'
]


from davos import config
from davos.core.config import DavosConfig
from davos.core.exceptions import DavosConfigError


import_environment = config.environment

if import_environment == 'Python':
    # noinspection PyUnresolvedReferences
    from davos.implementations.python import (
        _activate_helper,
        _deactivate_helper,
        _run_shell_command_helper,
        auto_restart_rerun,
        generate_parser_func,
        prompt_restart_rerun_buttons
    )
else:
    # noinspection PyUnresolvedReferences
    from davos.implementations.ipython_common import (
        _run_shell_command_helper,
        _set_custom_showsyntaxerror
    )

    _set_custom_showsyntaxerror()

    from davos.implementations.ipython_post7 import (
        _activate_helper,
        _deactivate_helper,
        generate_parser_func
    )
    if import_environment == 'Colaboratory':
        from davos.implementations.colab import (
            auto_restart_rerun,
            prompt_restart_rerun_buttons
        )
    else:
        from davos.implementations.jupyter import (
            auto_restart_rerun,
            prompt_restart_rerun_buttons
        )

from davos.core.core import smuggle, parse_line


# Implementation-specific wrapper around davos.core.core.parse_line
full_parser = generate_parser_func(parse_line)


########################################
#  ADDITIONAL DAVOS.CONFIG PROPERTIES  #
########################################
# some properties are added to the davos.core.config.DavosConfig class
# here rather than when it's initially defined, because they depend on
# an implementation-specific function that hasn't been determined yet.


# pylint: disable=unused-argument
# noinspection PyUnusedLocal
def _active_fget(conf):
    """getter for davos.config.active"""
    return config._active


def _active_fset(conf, value):
    """setter for davos.config.active"""
    if value is True:
        _activate_helper(smuggle, full_parser)
    elif value is False:
        _deactivate_helper(smuggle, full_parser)
    else:
        raise DavosConfigError('active', "field may be 'True' or 'False'")

    conf._active = value


DavosConfig.active = property(fget=_active_fget, fset=_active_fset)
