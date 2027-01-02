"""
Gives the active Project to child processes that run the same Python.

davos keeps a copy of this file, as `sitecustomize.py`, in a folder of
its own in `DAVOS_HOME`, and puts that folder first on `PYTHONPATH`.
Every Python started with that runs the copy before anything else, so it
must be valid in any version, never fail, and print nothing. It doesn't
import davos.
"""
import os
import site
import sys

__all__ = ['VARIABLE']

#: the environment variable with the prefix and build of the Python the
#: Project is for, the Project's site-packages and its name (one per line)
VARIABLE = 'DAVOS_CHILD_PROJECT'


def _build():
    """
    Which Python this is, as far as extension modules are concerned.

    The endings of their file names have its version and, unlike
    `sys.implementation.cache_tag`, tell the free-threaded and debug
    builds from the ordinary one.
    """
    from importlib.machinery import EXTENSION_SUFFIXES    # pylint: disable=import-outside-toplevel
    return ' '.join(EXTENSION_SUFFIXES)


def _program(argv):
    """The script or module (`-m`) a Python command line runs (`''`: neither)."""
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg[:1] != '-' or arg == '-':
            return os.path.basename(arg)
        if arg[:2] != '--':
            for j, letter in enumerate(arg[1:], 2):
                if letter == 'm':
                    return arg[j:] or ''.join(argv[i + 1:i + 2])
                if letter == 'c':
                    return ''
                if letter in 'WX':
                    i += not arg[j:]
                    break
        elif arg == '--check-hash-based-pycs':
            i += 1
        i += 1
    return ''


def _is_package_manager(program):
    """Whether `program` manages the packages of its own environment (pip, conda, mamba)."""
    name = program.lower().split('.')[0].rstrip('0123456789-')
    return name in ('pip', 'conda', 'mamba')


def _add(site_packages):
    """Put the Project where davos has it: first, then its editable installs."""
    with open(os.path.join(site_packages, '_davos_parent.pth'), encoding='utf-8') as file:
        parents = file.read().splitlines()
    paths, finders = list(sys.path), list(sys.meta_path)
    modules = dict((name, sys.modules.pop(name)) for name in list(sys.modules)
                   if name.startswith('__editable__'))
    # (first, so that a finder of its own is imported from there: that of another
    # checkout in the environment has the same module name if the version is the same)
    sys.path.insert(0, site_packages)
    site.addsitedir(site_packages)
    for name, module in modules.items():
        sys.modules.setdefault(name, module)
    # (the environment's own directories are there already, or were left out on purpose)
    own = [path for path in sys.path if path not in paths and path not in parents]
    own = [site_packages] + [path for path in own if path != site_packages]
    sys.path[:] = own + paths
    new = [finder for finder in sys.meta_path if finder not in finders
           and str(getattr(finder, '__module__', '')).startswith('__editable__')]
    others = [finder for finder in sys.meta_path if finder not in new]
    names = [getattr(finder, '__name__', '') for finder in others]
    start = names.index('PathFinder') if 'PathFinder' in names else len(others)
    sys.meta_path[:] = others[:start] + new + others[start:]
    # (for davos, if this process imports it)
    sys._davos_inherited = (own, new)    # pylint: disable=protected-access


def _main():
    """Add the Project if this is the Python it is for."""
    fields = os.environ.get(VARIABLE, '').split('\n')
    if (len(fields) != 4 or os.path.realpath(fields[0]) != os.path.realpath(sys.prefix)
            or fields[1] != _build() or not os.path.isdir(fields[2])):
        return
    if _is_package_manager(_program(sys.orig_argv)):
        # what it starts doesn't get the Project either
        del os.environ[VARIABLE]
        return
    streams = sys.stdout, sys.stderr
    with open(os.devnull, 'w', encoding='utf-8') as null:
        sys.stdout = sys.stderr = null
        try:
            _add(fields[2])
        finally:
            sys.stdout, sys.stderr = streams


def _run_hidden():
    """Run the `sitecustomize` that this one hides, if there is one."""
    this = sys.modules.pop('sitecustomize')
    try:
        import sitecustomize    # pylint: disable=import-outside-toplevel, unused-import
    except ImportError as e:
        if getattr(e, 'name', 'sitecustomize') != 'sitecustomize':
            raise
    finally:
        sys.modules.setdefault('sitecustomize', this)


if __name__ == 'sitecustomize':
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [_path for _path in sys.path if not _path or os.path.abspath(_path) != _here]
    try:
        _main()
    except BaseException:    # pylint: disable=broad-exception-caught
        pass
    _run_hidden()
