"""
Davos core functionality and utilities.

This module implements the IPython-independent parts of the `smuggle`
statement front-end: transforming `smuggle` statements (and their onion
comments) into calls to `davos.core.engine.smuggle()`, importing objects
by their qualified names, and prompting the user for yes/no input.
"""


__all__ = ['import_name', 'parse_line', 'prompt_input']


import io
import re
import tokenize

from davos.core.onion import Onion
from davos.core.exceptions import OnionParserError
from davos.core.regexps import onion_regex, smuggle_statement_regex


# `from <package>[.<module>[...]] smuggle <rest>`
_FROM_PREFIX_RE = re.compile(
    r'from *(?P<PKG>[a-zA-Z_]\w*(?: *\. *[a-zA-Z_]\w*)*) +smuggle +'
)
# `<indent><target> = ` before `smuggle <name>` (but not `==`)
_ASSIGN_RE = re.compile(r'^(?P<INDENT>\s*)(?P<TARGET>[A-Za-z_]\w*) *= *(?=smuggle +)')
_AS_RE = re.compile(r'\s+as\s+')
_OPEN_BRACKETS = frozenset('([{')
_CLOSE_BRACKETS = frozenset(')]}')


def import_name(name):
    """
    Import an object by its qualified name.

    Can be used to load a module, submodule, class, function, or other
    object, including in situations where the regular `import` statement
    would fail.

    Parameters
    ----------
    name : str
        The fully qualified name of the object to import

    Returns
    -------
    object
        The imported object

    See Also
    --------
    IPython.utils.importstring.import_item :
        https://github.com/ipython/ipython/blob/b3355a9/IPython/utils/importstring.py#L10

    Notes
    -----
    This is a near-exact reimplementation of
    `IPython.utils.importstring.import_item`. This version exists to
    make it available in pure Python environments where `IPython` may
    not be installed.
    """
    parts = name.rsplit('.', maxsplit=1)
    if len(parts) == 2:
        mod_name, obj_name = parts
        # built-in __import__ should be faster than importlib.__import__
        module = __import__(mod_name, fromlist=[obj_name])
        try:
            obj = getattr(module, obj_name)
        except AttributeError as e:
            raise ImportError(
                f'No module or object "{obj_name}" found in "{mod_name}"'
            ) from e
        return obj
    return __import__(parts[0])


def _split_statements(line):
    """
    Split a logical line into its `;`-separated simple statements.

    Only semicolons outside brackets, strings and comments separate
    statements. If `line` can't be tokenized, it is returned whole.

    Parameters
    ----------
    line : str
        A logical line of code.

    Returns
    -------
    list of str
        The statements' source text. `';'.join()`-ing them gives back
        `line`.
    """
    row_starts = [0]
    for physical in io.StringIO(line).readlines():
        row_starts.append(row_starts[-1] + len(physical))
    cuts = []
    depth = 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(line).readline):
            if tok.type != tokenize.OP:
                continue
            if tok.string in _OPEN_BRACKETS:
                depth += 1
            elif tok.string in _CLOSE_BRACKETS:
                depth -= 1
            elif tok.string == ';' and depth == 0:
                row, col = tok.start
                cuts.append(row_starts[row - 1] + col)
    except (tokenize.TokenError, SyntaxError):
        return [line]
    statements = []
    start = 0
    for cut in cuts:
        statements.append(line[start:cut])
        start = cut + 1
    statements.append(line[start:])
    return statements


def _ends_statement(after_chars):
    """
    Whether the text after a matched `smuggle` statement may follow it.

    Only whitespace, a comment, or a `;` (starting further statements)
    may. Anything else (a trailing comma, `if ...`) means the line isn't
    a `smuggle` statement, and is left for Python to reject.
    """
    rest = after_chars.lstrip()
    return not rest or rest[0] in '#;'


def _from_onion(smuggle_chars, after_chars):
    """
    The onion comment of a `from <package> smuggle ...` statement.

    The onion may be any comment inside the (parenthesized) names or the
    comment after the statement's last character. Returns `None` if
    there is none; raises `OnionParserError` if there are several.

    Taking everything from the first `#` on a line as its comment is
    safe: the regex only lets the statement's body contain names,
    aliases, commas, parentheses and comments, never string literals.
    """
    comments = [line[line.index('#'):]
                for line in smuggle_chars.splitlines() if '#' in line]
    first_after = after_chars.lstrip()
    if first_after.startswith('#'):
        comments.append(first_after.splitlines()[0])
    onions = [m.group() for m in map(onion_regex.match, comments) if m is not None]
    if len(onions) > 1:
        raise OnionParserError(
            f'Found {len(onions)} onion comments in one smuggle statement '
            f'({", ".join(map(repr, onions))}); only one onion comment is '
            'allowed per statement'
        )
    return onions[0] if onions else None


def _onion_arg(onion_chars):
    """
    The onion argument for a `smuggle()` call, e.g. `", 'pip: foo==1'"`.

    The onion comment is parsed (and so validated) here, so an invalid
    onion comment raises a `davos.core.exceptions.OnionParserError` (a
    `SyntaxError`) before the cell runs.
    """
    onion = Onion.parse(onion_chars)
    return f', {f"{onion.installer}: {onion.args_str}"!r}'


def _smuggle_calls(to_smuggle, package, onion_arg):
    """
    Assignment-form `smuggle()` calls for the names in a statement.

    Parameters
    ----------
    to_smuggle : str
        The comma-separated names (with optional aliases) following the
        `smuggle` keyword, without parentheses or comments.
    package : str or None
        For `from <package> smuggle ...` statements, the package name;
        otherwise, `None`.
    onion_arg : str
        The onion argument passed to the first call (`''` if none).

    Returns
    -------
    str
        The calls, separated by `"; "`.
    """
    calls = []
    for item in to_smuggle.split(','):
        if not item.strip():
            # trailing comma inside parentheses
            continue
        name_alias = _AS_RE.split(item.strip())
        name = ''.join(name_alias[0].split())
        alias = name_alias[1].strip() if len(name_alias) == 2 else None
        top_level = ''
        if package is not None:
            qualname = f'{package}.{name}'
            binding = alias or name
        else:
            qualname = name
            binding = alias or name.partition('.')[0]
            if alias is None and '.' in name:
                # `smuggle a.b` binds `a`, like `import a.b`
                top_level = ', top_level=True'
        calls.append(f'{binding} = smuggle("{qualname}"{onion_arg}{top_level})')
        onion_arg = ''
    return '; '.join(calls)


def _parse_assignment(text, assign):
    """
    Transform `<target> = smuggle <name>` (one name, no alias).

    Returns the same tuple as `_parse_statement()`, with the target
    assignment as the "calls" element, or `None` for any other shape
    (the line is then left for Python to reject).
    """
    match = smuggle_statement_regex.match(text[assign.end():])
    if match is None:
        return None
    groups = match.groupdict()
    smuggle_chars = groups['FULL_CMD']
    if _FROM_PREFIX_RE.match(smuggle_chars) is not None:
        return None
    onion_chars = groups['ONION']
    to_smuggle = smuggle_chars.split('smuggle', maxsplit=1)[1]
    if onion_chars is not None:
        to_smuggle = to_smuggle.replace(onion_chars, '')
    to_smuggle = to_smuggle.strip()
    if ',' in to_smuggle or '(' in to_smuggle or _AS_RE.search(f' {to_smuggle} '):
        return None
    name = ''.join(to_smuggle.split())
    onion_arg = '' if onion_chars is None else _onion_arg(onion_chars)
    call = f'{assign.group("TARGET")} = smuggle("{name}"{onion_arg})'
    after_chars = text[assign.end() + match.end('FULL_CMD'):]
    if groups['SEMICOLON_SEP'] is not None:
        after_chars = f'; {parse_line(after_chars.lstrip("; "))}'
    elif not _ends_statement(after_chars):
        # `x = smuggle a if b else c` isn't the assignment form
        return None
    return assign.group('INDENT'), call, after_chars


def _parse_statement(statement):
    """
    Transform a single simple statement if it is a `smuggle` statement.

    Parameters
    ----------
    statement : str
        One simple statement (no top-level semicolons).

    Returns
    -------
    tuple of str, or None
        `(leading_whitespace, smuggle_calls, trailing_text)`, or `None`
        if `statement` isn't a `smuggle` statement.
    """
    # backslash line continuations aren't part of the statement's syntax
    text = statement.replace('\\\n', ' ')
    assign = _ASSIGN_RE.match(text)
    if assign is not None:
        return _parse_assignment(text, assign)
    match = smuggle_statement_regex.match(text)
    if match is None:
        return None

    groups = match.groupdict()
    smuggle_chars = groups['FULL_CMD']
    before_chars = text[:match.start('FULL_CMD')]
    after_chars = text[match.end('FULL_CMD'):]
    from_match = _FROM_PREFIX_RE.match(smuggle_chars)
    if from_match is not None:
        # `from package[.module[...]] smuggle ...`
        package = ''.join(from_match.group('PKG').split())
        onion_chars = _from_onion(smuggle_chars, after_chars)
        has_semicolon_sep = groups['FROM_SEMICOLON_SEP'] is not None
        to_smuggle = smuggle_chars[from_match.end():]
        # remove comments (including the onion), then parentheses
        to_smuggle = ' '.join(l.split('#')[0] for l in to_smuggle.splitlines())
        to_smuggle = to_smuggle.replace('(', ' ').replace(')', ' ')
    else:
        package = None
        onion_chars = groups['ONION']
        has_semicolon_sep = groups['SEMICOLON_SEP'] is not None
        to_smuggle = smuggle_chars.split('smuggle', maxsplit=1)[1]
        if onion_chars is not None:
            to_smuggle = to_smuggle.replace(onion_chars, '')

    if not has_semicolon_sep and not _ends_statement(after_chars):
        # e.g. `smuggle os,` (a tuple): not a smuggle statement
        return None
    onion_arg = '' if onion_chars is None else _onion_arg(onion_chars)
    calls = _smuggle_calls(to_smuggle, package, onion_arg)
    if has_semicolon_sep:
        # only reachable if the line couldn't be tokenized
        after_chars = f'; {parse_line(after_chars.lstrip("; "))}'
    return before_chars, calls, after_chars


def parse_line(line):
    """
    Parse a single logical line of code, transforming `smuggle` statements.

    Each `smuggle` statement (with its optional onion comment) becomes
    one assignment per smuggled name, binding the name the equivalent
    `import` statement would bind to the result of a call to
    `davos.core.engine.smuggle()`:
    ```
    smuggle foo as bar    # pip: foo==1    ->  bar = smuggle("foo", 'pip: foo==1')
    smuggle a.b                            ->  a = smuggle("a.b", top_level=True)
    from a smuggle b, c as d    # pip: a   ->  b = smuggle("a.b", 'pip: a'); d = smuggle("a.c")
    ```
    The onion comment is passed to the first call only. `smuggle`
    statements may share a line with other statements separated by
    semicolons (`x = 1; smuggle os`).

    Parameters
    ----------
    line : str
        A logical line of Python code (possibly spanning several
        physical lines), without its final newline.

    Returns
    -------
    str
        The input line, with any `smuggle` statements replaced by
        assignments of calls to the `smuggle()` function, or `line`
        itself if it contains no `smuggle` statement.

    Raises
    ------
    davos.core.exceptions.OnionParserError
        If an onion comment is invalid (a `SyntaxError` subclass, so
        IPython reports it before the cell runs).

    See Also
    --------
    regexps.smuggle_statement_regex :
        Regexp for `smuggle` statements.
    davos.core.transform.transform_lines :
        Assembles logical lines and calls this function on each.

    Notes
    -----
    This function transforms "logical" lines rather than "physical"
    lines. In other words, line continuations and multi-line
    statements (including `smuggle` statements) are assembled from
    multiple physical lines before being passed to `parse_line()`.
    """
    if 'smuggle' not in line:
        return line
    statements = _split_statements(line)
    parsed = [_parse_statement(statement) for statement in statements]
    if not any(parsed):
        return line
    out = []
    for ix, (statement, result) in enumerate(zip(statements, parsed)):
        if result is None:
            out.append(statement)
        elif ix == 0:
            out.append(''.join(result))
        else:
            out.append(f' {result[1]}{result[2]}')
    return ';'.join(out)


def prompt_input(prompt, default=None, interrupt=None):
    """
    Prompt the user for [y]es/[n]o input, return a boolean accordingly.

    Parameters
    ----------
    prompt : str
        The prompt text presented on-screen to the user.
    default : {'y', 'yes', 'n', 'no'}, optional
        The default response if the user presses return without entering
        any text. if `None` (default), re-prompt the user until input is
        provided.
    interrupt : {'y', 'yes', 'n', 'no'}, optional
        The default response if a `KeyboardInterrupt` is raised
        (`CTRL + c` from the command line, "interrupt kernel/runtime"
        from a Jupyter/Colab notebook). If `None` (default), the
        exception is raised. Use with caution to avoid unexpected
        behavior and improperly silencing errors.

    Returns
    -------
    bool
        The boolean value corresponding to the user input (`True` for
        `'y'`/`'yes'`, `False` for `'n'`/`'no'`).

    Notes
    -----
    The `default` value is reflected in the casing of options displayed
    after the `prompt` text (e.g., "`[Y/n]`" if `default="yes"`)
    """
    response_values = {
        'yes': True,
        'y': True,
        'no': False,
        'n': False
    }
    if interrupt is not None:
        interrupt = interrupt.lower()
        if interrupt not in response_values:
            raise ValueError(
                f"'interrupt' must be one of {tuple(response_values.keys())}"
            )
    if default is not None:
        default = default.lower()
        try:
            default_value = response_values[default]
        except KeyError as e:
            raise ValueError(
                f"'default' must be one of: {tuple(response_values.keys())}"
            ) from e
        response_values[''] = default_value
        opts = '[Y/n]' if default_value else '[y/N]'
    else:
        opts = '[y/n]'

    while True:
        try:
            response = input(f"{prompt}\n{opts} ").lower()
            return response_values[response]
        except KeyboardInterrupt:
            if interrupt is not None:
                return response_values[interrupt]
            raise
        except KeyError:
            pass
