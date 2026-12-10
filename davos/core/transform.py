"""Logical-line source transformer, independent of any IPython version."""

__all__ = ['transform_lines']


import tokenize


def _logical_line_ends(lines):
    """
    Return the 1-based row on which each logical line of `lines` ends.

    A logical line ends at a `NEWLINE` token. Raises
    `tokenize.TokenError`, `SyntaxError` or `IndentationError` for input
    that cannot be tokenized (e.g., an unclosed bracket).
    """
    remaining = iter(lines)
    ends = []
    for tok in tokenize.generate_tokens(lambda: next(remaining, '')):
        if tok.type == tokenize.NEWLINE:
            ends.append(tok.start[0])
    return ends


def transform_lines(lines, line_parser):
    """
    Apply `line_parser` to every logical line in `lines`.

    Parameters
    ----------
    lines : list of str
        Physical lines of source (each ending in `"\\n"`), e.g. a
        notebook cell or a module.
    line_parser : callable
        Function that takes the text of one logical line (without its
        final newline) and returns the replacement text.

    Returns
    -------
    list of str
        `lines` with each logical line whose parsed text differs from its
        source replaced by a single physical line (`parsed + "\\n"`).
        All other lines are kept verbatim. If the input cannot be
        tokenized (`tokenize.TokenError`, `SyntaxError`,
        `IndentationError`), `lines` is returned unchanged so that the
        Python/IPython machinery reports the error.
    """
    try:
        ends = _logical_line_ends(lines)
    except (tokenize.TokenError, SyntaxError):    # IndentationError is a SyntaxError
        return lines

    out = []
    start = 0
    for end in ends:
        group = lines[start:end]
        start = end
        # blank and comment-only lines before the statement belong to
        # the token stream's group, but aren't part of the statement
        skip = 0
        while skip < len(group) - 1 and (
            not group[skip].strip() or group[skip].lstrip().startswith('#')
        ):
            skip += 1
        out.extend(group[:skip])
        stmt = group[skip:]
        source = ''.join(stmt)
        text = source[:-1] if source.endswith('\n') else source
        parsed = line_parser(text)
        if parsed == text:
            out.extend(stmt)
        else:
            out.append(f'{parsed}\n')
    out.extend(lines[start:])
    return out
