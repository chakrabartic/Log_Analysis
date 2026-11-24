"""Safe Markdown construction helpers shared by every report renderer."""

from __future__ import annotations

import re
from typing import Final

_TABLE_SPECIAL: Final = re.compile(r"([\\`*_{}\[\]<>|#])")
_BACKTICK_RUN: Final = re.compile(r"`+")


def escape_cell(text: object) -> str:
    """Makes arbitrary text safe inside a Markdown table cell.

    Collapses whitespace (a newline would end the row) and backslash-escapes
    characters that could open formatting, links, HTML or new cells.
    """
    single_line = " ".join(str(text).split())
    return _TABLE_SPECIAL.sub(r"\\\1", single_line)


def fenced(text: str, info: str = "text") -> str:
    """Wraps ``text`` in a code fence it can't break out of.

    The fence is one backtick longer than the longest backtick run in the
    content (CommonMark rule), so embedded triple backticks stay literal.
    """
    longest = max((len(run) for run in _BACKTICK_RUN.findall(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{info}\n{text}\n{fence}"
