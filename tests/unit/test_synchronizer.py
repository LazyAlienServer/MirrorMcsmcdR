import os
import shutil
import sys

import pytest

from mirror_mcsmcdr.config.synchronize_config import MissingConfig
from mirror_mcsmcdr.sync.history import SyncStats
from mirror_mcsmcdr.sync.synchronizer import ClassicWorldSynchronizer, MissingPath, PathsClash, SourceVanished, TargetAppeared, target_spelling

OLD = 1_000_000_000
case_insensitive = pytest.mark.skipif(sys.platform not in ("win32", "darwin"), reason="needs a case-insensitive file system")


def make_tree(root, files=(), dirs=()):
    for path in dirs:
        (root / path).mkdir(parents=True, exist_ok=True)
    for path, content in dict(files).items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(content)


def tree(root):
    """Every file under ``root`` with its content, and every empty directory as ``path/``."""
    found = {}
    for directory, dirs, files in os.walk(root):
        rel = os.path.relpath(directory, root).replace(os.sep, "/")
        prefix = "" if rel == "." else rel + "/"
        for name in files:
            found[prefix + name] = (root / prefix / name).read_text()
        if not dirs and not files and prefix:
            found[prefix] = None
    return found


def make_sync(world=("world",), extra=(), ignore=("session.lock",), retain=(), **missing):
    return ClassicWorldSynchronizer(list(world), list(extra), MissingConfig(**missing), 2, list(ignore), list(retain))


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "server"
    make_tree(root, {"world/level.dat": "level", "world/region/r.0.0.mca": "region", "world/session.lock": "lock"})
    return root


def run(sync, source, *targets):
    kept = []
    plan = sync.plan(str(source), [str(t) for t in targets])
    return plan, sync.sync(plan, kept.append), kept


# Plan: sync.missing (plan §12 M1, T1d)

@pytest.mark.parametrize("mode, refused", [("refuse", True), ("skip", False)])
def test_missing_source_world(source, tmp_path, mode, refused):
    target = tmp_path / "mirror"
    target.mkdir()
    plan = make_sync(world=["world", "lost"], source_world=mode).plan(str(source), [str(target)])
    expected = MissingPath("source_world", {"pattern": "lost", "source": str(source)})
    assert (plan.refused, plan.skipped) == (((expected,), ()) if refused else ((), (expected,)))
    assert plan.selection.worlds == ("world",)


@pytest.mark.parametrize("mode, refused", [("refuse", True), ("skip", False)])
def test_missing_extra_pattern(source, tmp_path, mode, refused):
    target = tmp_path / "mirror"
    target.mkdir()
    plan = make_sync(extra=["*.json"], extra_pattern=mode).plan(str(source), [str(target)])
    expected = MissingPath("extra_pattern", {"pattern": "*.json", "source": str(source)})
    assert (plan.refused, plan.skipped) == (((expected,), ()) if refused else ((), (expected,)))


@pytest.mark.parametrize("mode", ["refuse", "skip"])
def test_missing_target_refused_or_skipped(source, tmp_path, mode):
    present, absent = tmp_path / "mirror", tmp_path / "absent"
    present.mkdir()
    plan = make_sync(target=mode).plan(str(source), [str(present), str(absent)])
    expected = (MissingPath("target", {"path": str(absent)}),)
    assert (plan.refused, plan.skipped) == ((expected, ()) if mode == "refuse" else ((), expected))
    assert plan.targets == (str(present),)
    assert not absent.exists()


def test_missing_target_create_makes_nothing_at_plan_time(source, tmp_path):
    target = tmp_path / "mirror"
    plan = make_sync(target="create").plan(str(source), [str(target)])
    assert (plan.targets, plan.created, plan.refused) == ((str(target),), (str(target),), ())
    assert plan.existing_targets == ()
    assert not target.exists()


def test_missing_target_create_refuses_missing_parent(source, tmp_path):
    target = tmp_path / "no" / "mirror"
    plan = make_sync(target="create").plan(str(source), [str(target)])
    assert plan.refused == (MissingPath("target_parent", {"path": str(target)}),)
    assert plan.targets == ()
    assert not (tmp_path / "no").exists()


@pytest.mark.parametrize("mode", ["refuse", "skip", "create"])
def test_target_that_is_a_file_is_refused(source, tmp_path, mode):
    target = tmp_path / "mirror"
    target.write_text("not a directory")
    plan = make_sync(target=mode).plan(str(source), [str(target)])
    assert plan.refused == (MissingPath("target_not_directory", {"path": str(target)}),)


@pytest.mark.parametrize("mode", ["create", "refuse"])
def test_target_lacking_world(source, tmp_path, mode):
    target = tmp_path / "mirror"
    target.mkdir()
    plan = make_sync(target_world=mode).plan(str(source), [str(target)])
    expected = (MissingPath("target_world", {"path": str(target / "world")}),) if mode == "refuse" else ()
    assert plan.refused == expected
    assert not (target / "world").exists()


def test_all_skipped_plan_is_empty(source, tmp_path):
    target = tmp_path / "mirror"
    target.mkdir()
    assert make_sync(world=["lost"], source_world="skip").plan(str(source), [str(target)]).empty
    assert make_sync(target="skip").plan(str(source), [str(tmp_path / "absent")]).empty
    assert not make_sync().plan(str(source), [str(target)]).empty


def test_same_target_spelled_twice_synced_once(source, tmp_path):
    target = tmp_path / "mirror"
    target.mkdir()
    plan = make_sync().plan(str(source), [str(target), str(tmp_path / "x" / ".." / "mirror")])
    assert plan.targets == (str(target),)


# Checks before the stop

def test_overlapping_source_and_target(source, tmp_path):
    sync = make_sync()
    nested = source / "world" / "copy"
    assert sync.overlapping(str(source), [str(nested)], ["world"]) == [(str(source / "world"), str(nested / "world"))]
    # The same directory under another spelling.
    alias = str(tmp_path / "other" / ".." / "server")
    assert sync.overlapping(str(source), [alias], ["world"]) == [(str(source / "world"), os.path.join(alias, "world"))]
    assert sync.overlapping(str(source), [str(tmp_path / "mirror")], ["world"]) == []


@case_insensitive
def test_overlapping_detects_case_variant(source):
    alias = str(source).upper()
    assert make_sync().overlapping(str(source), [alias], ["world"]) != []


def test_nested_targets(tmp_path):
    a, b = tmp_path / "a", tmp_path / "a" / "world"
    sync = make_sync()
    assert sync.nested_targets([str(a), str(b)], ["world"]) == [(str(a / "world"), str(b / "world"))]
    assert sync.nested_targets([str(a), str(tmp_path / "b")], ["world"]) == []


def test_clashing_extra_types(tmp_path):
    source, target = tmp_path / "server", tmp_path / "mirror"
    make_tree(source, {"config/a.txt": "a", "plugins/p.json": "p", "kept/x": "x", "ok/y": "y"})
    # config: directory vs file; plugins/p.json: the parent is a file; kept is retained; ok matches.
    make_tree(target, {"config": "file", "plugins": "file", "kept": "file", "ok/y": "old"})
    sync = make_sync(extra=["config/", "plugins/p.json", "kept/", "ok/"], retain=["kept"])
    clashes = sync.clashing(str(source), [str(target)], ["config", "plugins/p.json", "kept", "ok"])
    assert clashes == [(str(source / "config"), str(target / "config")), (str(source / "plugins" / "p.json"), str(target / "plugins"))]
    make_tree(source, {"file.txt": "f"})
    make_tree(target, dirs=["file.txt"])
    assert sync.clashing(str(source), [str(target)], ["file.txt"]) == [(str(source / "file.txt"), str(target / "file.txt"))]


# Revalidate: checked again after the stop (plan §16 "Recheck before copying")

def test_source_world_vanished_after_plan(source, tmp_path):
    target = tmp_path / "mirror"
    make_tree(target, {"world/level.dat": "old"})
    sync = make_sync()
    plan = sync.plan(str(source), [str(target)])
    shutil.rmtree(source / "world")
    with pytest.raises(SourceVanished) as info:
        sync.sync(plan, lambda path: None)
    assert info.value.path == str(source / "world")
    assert tree(target) == {"world/level.dat": "old"}


def test_source_world_replaced_by_file_counts_as_vanished(source, tmp_path):
    target = tmp_path / "mirror"
    target.mkdir()
    sync = make_sync()
    plan = sync.plan(str(source), [str(target)])
    shutil.rmtree(source / "world")
    (source / "world").write_text("file")
    with pytest.raises(SourceVanished):
        sync.revalidate(plan)


def test_planned_target_appeared(source, tmp_path):
    target = tmp_path / "mirror"
    sync = make_sync(target="create")
    plan = sync.plan(str(source), [str(target)])
    target.mkdir()
    (target / "data").write_text("unbacked")
    with pytest.raises(TargetAppeared) as info:
        sync.sync(plan, lambda path: None)
    assert info.value.path == str(target)
    assert tree(target) == {"data": "unbacked"}


def test_clash_appearing_after_plan_removes_created_targets(source, tmp_path):
    make_tree(source, {"config/a.txt": "a"})
    existing, created = tmp_path / "mirror", tmp_path / "new"
    make_tree(existing, {"config/a.txt": "old"})
    sync = make_sync(extra=["config/"], target="create")
    plan = sync.plan(str(source), [str(existing), str(created)])
    assert plan.created == (str(created),)
    shutil.rmtree(existing / "config")
    (existing / "config").write_text("file")
    with pytest.raises(PathsClash) as info:
        sync.revalidate(plan)
    assert info.value.pairs == [(str(source / "config"), str(existing / "config"))]
    # An empty created target would be refused next time as lacking the worlds.
    assert not created.exists()


# Sync

def test_sync_world_copies_changes_and_deletes_target_only(source, tmp_path):
    target = tmp_path / "mirror"
    make_tree(source, {"world/same.dat": "same", "world/new/n.dat": "n"})
    make_tree(target, {
        "world/level.dat": "stale", "world/same.dat": "same", "world/session.lock": "lock",
        "world/orphan.dat": "x", "world/gone/deep/g.dat": "g", "outside.txt": "keep",
    })
    os.utime(target / "world" / "same.dat", (OLD, OLD))
    plan, stats, _ = run(make_sync(), source, target)
    assert tree(target) == {
        "world/level.dat": "level", "world/same.dat": "same", "world/new/n.dat": "n",
        "world/region/r.0.0.mca": "region", "outside.txt": "keep",
    }
    assert os.stat(target / "world" / "same.dat").st_mtime == OLD
    # Copied: level.dat, n.dat, r.0.0.mca. Deleted: session.lock, orphan.dat, g.dat; gone/deep and gone.
    assert stats == SyncStats(copied=3, deleted_files=3, deleted_dirs=2)
    assert stats.changed


def test_sync_twice_changes_nothing(source, tmp_path):
    target = tmp_path / "mirror"
    target.mkdir()
    run(make_sync(), source, target)
    _, stats, _ = run(make_sync(), source, target)
    assert stats == SyncStats()
    assert not stats.changed


def test_retained_paths_not_copied_and_target_copy_kept(source, tmp_path):
    target = tmp_path / "mirror"
    make_tree(source, {"world/carpet.conf": "source", "world/data/keep.cfg": "source"})
    make_tree(target, {"world/carpet.conf": "target", "world/data/keep.cfg": "target", "world/data/only.cfg": "target", "world/mine.cfg": "target"})
    _, stats, _ = run(make_sync(retain=["carpet.conf", "*.cfg"]), source, target)
    files = tree(target)
    assert (files["world/carpet.conf"], files["world/data/keep.cfg"], files["world/data/only.cfg"], files["world/mine.cfg"]) == ("target",) * 4
    assert stats.deleted_files == 0


def test_ignored_paths_not_copied_and_deleted_in_target(source, tmp_path):
    target = tmp_path / "mirror"
    make_tree(source, {"world/cache/c.bin": "c"})
    make_tree(target, {"world/session.lock": "old", "world/cache/old.bin": "o"})
    run(make_sync(ignore=["session.lock", "world/cache/"]), source, target)
    assert "world/session.lock" not in tree(target)
    assert not (target / "world" / "cache" / "c.bin").exists()
    assert not (target / "world" / "cache" / "old.bin").exists()


def test_file_replacing_directory_with_retained_content_is_kept(source, tmp_path):
    # S07: retained content wins; on_kept receives the target directory.
    target = tmp_path / "mirror"
    make_tree(source, {"world/data": "file"})
    make_tree(target, {"world/data/keep.cfg": "mine", "world/data/other": "x"})
    _, _, kept = run(make_sync(retain=["keep.cfg"]), source, target)
    assert kept == [str(target / "world" / "data")]
    assert (target / "world" / "data" / "keep.cfg").read_text() == "mine"


def test_type_changes_inside_world(source, tmp_path):
    target = tmp_path / "mirror"
    make_tree(source, {"world/a/inner": "i", "world/b": "file"})
    make_tree(target, {"world/a": "file", "world/b/x": "x"})
    _, stats, kept = run(make_sync(), source, target)
    assert (tree(target)["world/a/inner"], tree(target)["world/b"]) == ("i", "file")
    assert kept == []
    assert (stats.deleted_files, stats.deleted_dirs) == (2, 1)


def test_extras(source, tmp_path):
    target = tmp_path / "mirror"
    make_tree(source, {
        "server.properties": "new", "same.json": "same",
        "config/a.toml": "a", "config/session.lock": "l",
        "plugins/p/conf.json": "p",
    })
    make_tree(target, {
        "server.properties": "old", "same.json": "same",
        "config/a.toml": "old", "config/stale.toml": "s",
        "mine.json": "target only", "notes.txt": "n",
    })
    os.utime(target / "same.json", (OLD, OLD))
    sync = make_sync(extra=["server.properties", "*.json", "config/"])
    _, stats, _ = run(sync, source, target)
    files = tree(target)
    assert files["server.properties"] == "new"
    assert os.stat(target / "same.json").st_mtime == OLD
    # A matched directory is synced like a world; missing parents are created; target-only paths stay (T1c).
    assert {k: v for k, v in files.items() if k.startswith("config/")} == {"config/a.toml": "a"}
    assert files["plugins/p/conf.json"] == "p"
    assert (files["mine.json"], files["notes.txt"]) == ("target only", "n")
    # Copied: server.properties, a.toml, conf.json, level.dat, r.0.0.mca. Deleted: stale.toml.
    assert stats == SyncStats(copied=5, deleted_files=1, deleted_dirs=0)


def test_created_targets_and_worlds(source, tmp_path):
    lacking, new = tmp_path / "lacking", tmp_path / "new"
    lacking.mkdir()
    plan, stats, _ = run(make_sync(target="create"), source, lacking, new)
    expected = {"world/level.dat": "level", "world/region/r.0.0.mca": "region"}
    assert tree(lacking) == tree(new) == expected
    assert stats == SyncStats(copied=4)


@case_insensitive
def test_retain_matches_target_spelling(tmp_path):
    # S02: a target entry is retained when its own name matches, even if the source spells it differently.
    source, target = tmp_path / "server", tmp_path / "mirror"
    make_tree(source, {"world/Carpet.conf": "source"})
    make_tree(target, {"world/carpet.conf": "target"})
    run(make_sync(retain=["world/carpet.conf"]), source, target)
    assert os.listdir(target / "world") == ["carpet.conf"]
    assert (target / "world" / "carpet.conf").read_text() == "target"
    assert target_spelling(str(target), "WORLD/CARPET.CONF") == "world/carpet.conf"


def test_concurrency_must_be_positive():
    with pytest.raises(ValueError):
        ClassicWorldSynchronizer(["world"], [], MissingConfig(), 0, [], [])
