import json
import os
import secrets
import time
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path
from threading import Lock
from typing import Any, Optional


@dataclass(frozen=True)
class TextRef:
    """
    A translation kept as its key and values instead of its text, so that each reader gets it in their own language.

    Keys stored in the history must keep their name and placeholders, or old records cannot be shown.
    """

    key: str
    # A value is a string, a number, or another TextRef.
    kwargs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "kwargs": {name: value.to_dict() if isinstance(value, TextRef) else value for name, value in self.kwargs.items()}}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TextRef":
        """:raises KeyError: ``key`` is missing."""
        kwargs = data.get("kwargs", {})
        return cls(data["key"], {name: cls.from_dict(value) if isinstance(value, dict) else value for name, value in kwargs.items()})


class SyncStatus(str, Enum):
    SUCCESS = "success"
    IDENTICAL = "identical"
    FAILED = "failed"


@dataclass(frozen=True)
class SyncStats:
    """What a sync that ran to the end did."""

    copied: int = 0
    deleted_files: int = 0
    deleted_dirs: int = 0
    # Only a count: the skipped paths go to the console only.
    skipped: int = 0

    @property
    def changed(self) -> bool:
        """Whether the sync changed any target."""
        return self.copied != 0 or self.deleted_files != 0 or self.deleted_dirs != 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SyncStats":
        """Parse what :func:`dataclasses.asdict` made; a missing count is 0."""
        return cls(**{f.name: data.get(f.name, 0) for f in fields(cls)})


@dataclass(frozen=True)
class SyncRecord:
    """One sync in the history; :meth:`to_dict` and :meth:`from_dict` convert it to and from its JSON entry."""

    time: str
    operator: str
    status: SyncStatus
    duration: Optional[str] = None
    # Empty for a failed sync.
    stats: SyncStats = field(default_factory=SyncStats)
    # For a failed sync: why it was refused, or else what the unexpected error was.
    reason: Optional[TextRef] = None
    exception: Optional[str] = None
    backup_id: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        detail: dict[str, Any]
        if self.status == SyncStatus.FAILED:
            detail = {"reason": self.reason.to_dict()} if self.reason is not None else {"exception": self.exception}
        else:
            detail = {"duration": self.duration, "stats": asdict(self.stats)}
        data: dict[str, Any] = {
            "time": self.time,
            "operator": self.operator,
            "status": self.status.value,
            "detail": detail,
        }
        if self.backup_id is not None:
            data["backup_id"] = self.backup_id
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SyncRecord":
        """
        Parse a JSON entry made by :meth:`to_dict`.

        :raises KeyError: A required key is missing.
        :raises ValueError: The status is unknown or ``backup_id`` is not an integer.
        """
        detail = data.get("detail", {})
        if "stats" in detail:
            stats = SyncStats.from_dict(detail["stats"])
        else:
            # Records of older versions hold the counts in the detail, or only the skipped paths.
            skipped = detail["skipped_count"] if "skipped_count" in detail else len(detail.get("paths_notfound", []))
            stats = SyncStats(copied=detail.get("changed_files_count", 0), skipped=skipped)
        backup_id = data.get("backup_id")
        if backup_id is not None and type(backup_id) is not int:
            raise ValueError("backup_id must be an integer")
        return cls(
            time=data["time"],
            operator=data["operator"],
            status=SyncStatus(data["status"]),
            duration=detail.get("duration"),
            stats=stats,
            reason=TextRef.from_dict(detail["reason"]) if "reason" in detail else None,
            exception=detail.get("exception"),
            backup_id=backup_id,
        )


class SyncHistory:
    """The sync history stored as a JSON list, newest first; safe to use from several threads."""

    def __init__(self, path: Path, max_count: int) -> None:
        """
        :param max_count: How many records to keep; -1 keeps all, 0 keeps none.
        :raises ValueError: ``max_count`` is not -1 or a non-negative integer.
        """
        if max_count < -1:
            raise ValueError("max_history_count must be -1 or a non-negative integer")
        self.path = path
        self.max_count = max_count
        self.lock = Lock()

    def read(self) -> list[SyncRecord]:
        """Return stored records, newest first; entries that cannot be parsed are skipped."""
        with self.lock:
            entries = self._read_unlocked()
        records = []
        for entry in entries:
            try:
                records.append(SyncRecord.from_dict(entry))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        return records

    def append(self, record: SyncRecord) -> None:
        """Store ``record`` as the newest entry and drop the oldest beyond ``max_count``."""
        if self.max_count == 0:
            return
        with self.lock:
            history = [record.to_dict(), *self._read_unlocked()]
            if self.max_count != -1:
                history = history[:self.max_count]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.path.with_suffix(".json.tmp")
            with temp_path.open("w", encoding="utf-8") as file:
                json.dump(history, file, ensure_ascii=False, indent=2)
            os.replace(temp_path, self.path)

    def _read_unlocked(self) -> list[Any]:
        """Move corrupt history aside before starting over. The caller holds the lock."""
        try:
            file = self.path.open("r", encoding="utf-8")
        except FileNotFoundError:
            return []
        with file:
            try:
                history = json.load(file)
            except (json.JSONDecodeError, UnicodeDecodeError):
                history = None
        if isinstance(history, list):
            return history
        stamp = time.strftime("%Y%m%d-%H%M%S")
        while True:
            broken = self.path.with_name(f"{self.path.name}.{stamp}-{secrets.token_hex(3)}.broken")
            try:
                broken.touch(exist_ok=False)
                break
            except FileExistsError:
                continue
        try:
            os.replace(self.path, broken)
        except OSError:
            broken.unlink(missing_ok=True)
            raise
        return []
