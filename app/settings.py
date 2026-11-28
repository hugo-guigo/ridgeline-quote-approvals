"""Service settings. Everything can be overridden with environment variables."""
import os
from datetime import date, datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DEFAULT_AS_OF = "2026-10-12T09:30:00-05:00"

REPORTING_DIR = Path(os.environ.get("REPORTING_DIR", BASE_DIR / "reporting_db"))
DRAFTS_PATH = Path(os.environ.get("DRAFTS_PATH", BASE_DIR / "draft_quotes.json"))


def as_of() -> datetime:
    """The service's notion of "now" (timezone-aware), from AS_OF."""
    value = datetime.fromisoformat(os.environ.get("AS_OF", DEFAULT_AS_OF))
    if value.tzinfo is None:
        raise ValueError("AS_OF must include a UTC offset, e.g. 2026-10-12T09:30:00-05:00")
    return value


def today() -> date:
    """Today's date in the AS_OF offset (Central by default)."""
    return as_of().date()
