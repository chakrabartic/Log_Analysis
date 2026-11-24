"""Ground-truth mock answers for offline dry runs (``--mock``).

Was a nine-branch if/elif chain inside the harness; now it's data. Rows are
matched in order on a substring of the question ID; the first match wins.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

_PROMPT_PREVIEW_CHARS: Final = 60

GROUND_TRUTH: Final[tuple[tuple[str, str], ...]] = (
    ("vendor-payment-total",
     "The total of all vendor payments made to [Cable Plus Distributors](/vendor/721) in "
     "July 2025 is $11,874.90 USD."),
    ("vendor-payment-bill-payments-created",
     "No bill payments were created in July 2025 in the system."),
    ("coverage-expansion_q13",
     "Comparing total sales by item for FY 2025 against FY 2024 for the [Canada](/subsidiary/3) "
     "subsidiary: Both FY 2024 and FY 2025 show $0.00 sales across all items."),
    ("income-statement", "The total net earnings for 2025 is $2,192,672.67 USD."),
    ("planner-multiturn-01-turn01",
     "Sales orders for Tavu Associates in 2025: SO1002 (6/23/2025), SO1005 (7/6/2025), "
     "SO1008 (7/20/2025), SO1012 (8/2/2025), SO1015 (8/6/2025), SO1020 (8/27/2025)."),
    ("planner-multiturn-01-turn02",
     "Here is the pie chart of sales orders by status for Tavu Associates: Pending "
     "Fulfillment $42,500, Billed $30,800."),
    ("ra-filtered-records-07",
     "Vendor bills for Harris Technology dated August 1 to August 31, 2025: Bill 155 (7068), "
     "Bill 156 (7070), Bill 167 (7106), Bill 168 (7104), Bill 179 (7146), Bill 180 (7148), "
     "Bill 186 (7160)."),
    ("ra-filtered-records-08",
     "Vendor bills for Cable Plus Distributors dated August 1 to September 30, 2025: Bill "
     "34078 (7056), Bill 7058, Bill 7092, Bill 7094, Bill 7134, Bill 7136, Bill 7154, "
     "Bill 27009."),
    ("ra-filtered-records-10",
     "All transactions for Botique 2021 from July 2025: 11 Invoices, 11 Payments, and "
     "verified 0 Sales Order records."),
)


def generate_groundtruth_mock(question_id: str, prompt: str, keywords: Sequence[str]) -> str:
    """Returns a ground-truth-compliant answer that contains every expected keyword."""
    keyword_text = ", ".join(keywords)
    for pattern, answer in GROUND_TRUTH:
        if pattern in question_id:
            return f"{answer} {keyword_text}"
    return (
        f"Matching NetSuite records for prompt '{prompt[:_PROMPT_PREVIEW_CHARS]}...': "
        f"{keyword_text} retrieved."
    )
