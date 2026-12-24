import json
import re
from pathlib import Path

import pytest

from mirror_mcsmcdr.sync.history import SyncHistory, SyncRecord, SyncStats, SyncStatus, TextRef

# Only "moved aside" is documented (_read_unlocked docstring); the name just has to stay next to the history.
BROKEN_NAME = re.compile(r"history\.json\..+\.broken")

SUCCESS = SyncRecord(
    time="2026-12-01 10:00:00",
    operator="Alice",
    status=SyncStatus.SUCCESS,
    duration="3.2s",
    stats=SyncStats(copied=4, deleted_files=2, deleted_dirs=1, skipped=3),
    backup_id=7,
)
IDENTICAL = SyncRecord(time="2026-12-01 11:00:00", operator="Console", status=SyncStatus.IDENTICAL, duration="0.5s")
REFUSED = SyncRecord(
    time="2026-12-01 12:00:00",
    operator="Bob",
    status=SyncStatus.FAILED,
    reason=TextRef("sync.missing.refused", {"count": 2, "detail": TextRef("sync.missing.target", {"path": "/srv/目标"})}),
    backup_id=8,
)
CRASHED = SyncRecord(time="2026-12-01 13:00:00", operator="Bob", status=SyncStatus.FAILED, exception="OSError: disk full")


def make_history(tmp_path: Path, max_count: int = -1) -> SyncHistory:
    return SyncHistory(tmp_path / "history.json", max_count)


def entry(**detail: object) -> dict:
    return {"time": "t", "operator": "op", "status": "success", "detail": detail}


def test_round_trip_keeps_every_field_newest_first(tmp_path: Path) -> None:
    history = make_history(tmp_path)
    for record in (SUCCESS, IDENTICAL, REFUSED, CRASHED):
        history.append(record)

    assert make_history(tmp_path).read() == [CRASHED, REFUSED, IDENTICAL, SUCCESS]


@pytest.mark.parametrize(("max_count", "kept"), [(2, [CRASHED, REFUSED]), (1, [CRASHED]), (-1, [CRASHED, REFUSED, SUCCESS])])
def test_max_count_drops_the_oldest(tmp_path: Path, max_count: int, kept: list) -> None:
    history = make_history(tmp_path, max_count)
    for record in (SUCCESS, REFUSED, CRASHED):
        history.append(record)

    assert history.read() == kept
    assert len(json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))) == len(kept)


def test_max_count_zero_stores_nothing(tmp_path: Path) -> None:
    history = make_history(tmp_path, 0)
    history.append(SUCCESS)

    assert history.read() == []
    assert not (tmp_path / "history.json").exists()


def test_max_count_below_minus_one_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        make_history(tmp_path, -2)


def test_old_and_unparseable_entries(tmp_path: Path) -> None:
    entries = [
        # Older versions: counts in the detail, or only the skipped paths (plan M3).
        entry(duration="1s", changed_files_count=5, paths_notfound=["a", "b"]),
        entry(duration="1s", changed_files_count=1, skipped_count=4, paths_notfound=["a"]),
        # Stats written before a count existed: the missing count is 0.
        entry(duration="1s", stats={"copied": 6}),
        {"operator": "op", "status": "success", "detail": {}},
        {"time": "t", "operator": "op", "status": "aborted", "detail": {}},
        {"time": "t", "operator": "op", "status": "success", "detail": {}, "backup_id": "3"},
        {"time": "t", "operator": "op", "status": "failed", "detail": {"reason": {"kwargs": {}}}},
        "not an entry",
        entry(),
    ]
    (tmp_path / "history.json").write_text(json.dumps(entries), encoding="utf-8")

    records = make_history(tmp_path).read()

    assert [r.stats for r in records] == [
        SyncStats(copied=5, skipped=2),
        SyncStats(copied=1, skipped=4),
        SyncStats(copied=6),
        SyncStats(),
    ]
    assert records[0].duration == "1s"


@pytest.mark.parametrize("content", [b"[{broken", b'{"time": "t"}', b"null", b"\xff\xfe\x00["])
def test_corrupt_file_is_moved_aside_and_history_restarts(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "history.json"
    path.write_bytes(content)
    history = make_history(tmp_path)

    assert history.read() == []
    [broken] = [p for p in tmp_path.iterdir() if p.name != "history.json"]
    assert BROKEN_NAME.fullmatch(broken.name)
    assert broken.read_bytes() == content

    history.append(SUCCESS)
    assert history.read() == [SUCCESS]
    assert broken.read_bytes() == content
