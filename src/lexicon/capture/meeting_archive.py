"""Pacific calendar retention for meeting notes and transcripts."""

from calendar import monthrange
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")


def retention_cutoff(now: datetime | None = None) -> date:
    today = (now or datetime.now(PACIFIC)).astimezone(PACIFIC).date()
    year, month = divmod(today.year * 12 + today.month - 3, 12)
    month += 1
    return date(year, month, min(today.day, monthrange(year, month)[1]))


def destination(directory: str, meeting_date: str, cutoff: date) -> str:
    meeting = date.fromisoformat(meeting_date)
    return f"{directory}/archive/{meeting.year:04d}" if meeting < cutoff else directory


def is_year(value: str) -> bool:
    return len(value) == 4 and value.isascii() and value.isdigit()


def archive_path(parts: tuple[str, ...]) -> bool:
    return len(parts) >= 3 and parts[0] == "archive" and is_year(parts[1])


def retention_dirs(base: Path):
    if base.is_dir():
        yield base
    archive = base / "archive"
    if archive.is_dir() and not archive.is_symlink():
        yield from sorted(
            path for path in archive.iterdir()
            if is_year(path.name) and path.is_dir() and not path.is_symlink()
        )
