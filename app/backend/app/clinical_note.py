"""The Clinical Note concept (T-0012, PDHC Clinical Note v1.0).

plan.pdhc owns the concept; this is the one GUID contract.pdhc names, so that
the contract editor always offers it. gateway.pdhc refuses a spontaneous
Clinical Note unless the contract's return_scope contains it, even for a
contract with no scope at all.
"""
from __future__ import annotations

from typing import Any

CONCEPT_GUID = "00000000-0000-4000-8000-00000000c101"
CONCEPT_NAME = "Clinical Note"


def ensure_listed(payload: Any) -> Any:
    """plan.pdhc's concept list with Clinical Note in it.

    plan caps a page at 200 concepts, so a longer catalogue can leave it out.
    Offering it bypasses nothing: saving a contract still checks every scope
    concept against plan.pdhc.
    """
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or any(
            isinstance(c, dict) and str(c.get("guid") or "").lower() == CONCEPT_GUID
            for c in items):
        return payload
    items = [*items, {"guid": CONCEPT_GUID, "concept_name": CONCEPT_NAME}]
    return {**payload, "items": items} if isinstance(payload, dict) else items
