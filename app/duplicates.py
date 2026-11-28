"""Duplicate detection: same rfq_id and same set of (part_number, quantity, unit)
as an earlier draft created within the duplicate window (24h by default)."""
from datetime import datetime, timedelta
from decimal import Decimal


def signature(draft: dict) -> tuple:
    lines = frozenset((l["part_number"], Decimal(str(l["quantity"])), l["unit"])
                      for l in draft["lines"])
    return draft["rfq_id"], lines


class DuplicateDetector:
    """Feed drafts in order. Originals are remembered; duplicates are not, so
    `duplicate_of` always points at the original draft."""

    def __init__(self, window: timedelta = timedelta(hours=24)):
        self.window = window
        self._seen = []  # (signature, created_at, draft_id)

    def check(self, draft: dict):
        """Return the original's draft_id if `draft` is a duplicate, else None
        (and remember the draft as an original)."""
        sig = signature(draft)
        created = datetime.fromisoformat(draft["created_at"])
        for seen_sig, seen_created, seen_id in self._seen:
            if seen_sig == sig and abs(created - seen_created) <= self.window:
                return seen_id
        self._seen.append((sig, created, draft["draft_id"]))
        return None
