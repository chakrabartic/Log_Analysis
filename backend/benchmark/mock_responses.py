"""Mock answers for offline dry runs (``--mock``).

A profile may supply ground-truth answers (``mock_answers.json``) as ordered
``(pattern, answer)`` rows, matched on a substring of the question ID; the
first match wins. Questions without a row get a generic answer that contains
the expected keywords, which exercises the harness end to end without any
domain knowledge.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

_PROMPT_PREVIEW_CHARS: Final = 60

MockAnswers = Sequence[tuple[str, str]]


def generate_mock_answer(
    question_id: str, prompt: str, keywords: Sequence[str], answers: MockAnswers = ()
) -> str:
    """Returns a mock answer that contains every expected keyword."""
    keyword_text = ", ".join(keywords)
    for pattern, answer in answers:
        if pattern in question_id:
            return f"{answer} {keyword_text}"
    return (
        f"Mock answer for prompt '{prompt[:_PROMPT_PREVIEW_CHARS]}...': "
        f"{keyword_text} retrieved."
    )
