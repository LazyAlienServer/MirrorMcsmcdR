import os

import pytest

from mirror_mcsmcdr.sync.selection import PathPatterns, Selector, compile_patterns


def make_tree(root, *paths):
    """Create each path under ``root``; a path ending with ``/`` is a directory, any other a file."""
    for path in paths:
        full = root / path
        if path.endswith("/"):
            full.mkdir(parents=True, exist_ok=True)
        else:
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(path)


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "server"
    make_tree(
        root,
        "world/level.dat", "world/config/inner.json",
        "world_nether/", "world_the_end/",
        "world_backup.zip",
        "config/a.json", "config/deep/b.json",
        "plugins/x/data.json",
        "top.json", "server.properties",
    )
    return root


def select(source, world, extra=()):
    return Selector(world, list(extra)).select(str(source))


def test_world_selects_top_level_directories_only(source):
    make_tree(source, "plugins/world/")
    selection = select(source, ["world*"])
    assert selection.worlds == ("world", "world_nether", "world_the_end")
    # A top-level file is not a world; it is reported instead.
    assert selection.world_files == ("world_backup.zip",)
    assert selection.missing_worlds == ()


def test_negated_world_pattern_excludes(source):
    selection = select(source, ["world*", "!world_the_end"])
    assert selection.worlds == ("world", "world_nether")


def test_world_matching_is_case_sensitive(source):
    selection = select(source, ["World"])
    assert selection.worlds == ()
    assert selection.missing_worlds == ("World",)


def test_missing_worlds_reported_per_pattern(source):
    # P2: each non-negated pattern on its own; `!` never missing; a pattern hitting only top-level files is missing.
    selection = select(source, ["world", "nope*", "!absent", "*.zip"])
    assert selection.worlds == ("world",)
    assert selection.missing_worlds == ("nope*", "*.zip")
    assert selection.world_files == ("world_backup.zip",)


def test_missing_source_reports_every_pattern(tmp_path):
    selection = select(tmp_path / "absent", ["world"], ["*.json"])
    assert selection.paths == ()
    assert selection.missing_worlds == ("world",)
    assert selection.missing_extras == ("*.json",)
    assert selection.unreadable == ()


def test_extras_match_at_any_depth_outside_worlds(source):
    selection = select(source, ["world"], ["*.json"])
    # world/config/inner.json belongs to the world and is not an extra.
    assert sorted(selection.extras) == ["config/a.json", "config/deep/b.json", "plugins/x/data.json", "top.json"]
    assert selection.paths == ("world",) + selection.extras


def test_matched_extra_directory_is_not_descended(source):
    selection = select(source, ["world"], ["config/", "deep/"])
    assert selection.extras == ("config",)
    # deep/ matches only inside a selected directory: not selected, but not missing either.
    assert selection.missing_extras == ()


def test_extras_inside_unselected_world_are_found(source):
    selection = select(source, ["world_nether"], ["inner.json"])
    assert selection.extras == ("world/config/inner.json",)


def test_missing_extra_patterns(source):
    selection = select(source, ["world"], ["*.json", "nothing*", "!top.json", "world/level.dat"])
    assert selection.missing_extras == ("nothing*", "world/level.dat")
    assert "top.json" not in selection.extras


def test_extra_file_matched_by_world_is_not_reported_as_world_file(source):
    selection = select(source, ["world*"], ["world_backup.zip"])
    assert selection.extras == ("world_backup.zip",)
    assert selection.world_files == ()


@pytest.fixture
def unreadable_dir(monkeypatch):
    """Make ``os.scandir`` fail for the directories added to the returned set, on any platform and as any user."""
    denied = set()
    real_scandir = os.scandir

    def scandir(path="."):
        if os.path.normcase(os.path.abspath(path)) in denied:
            raise PermissionError(13, "Permission denied", path)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    return lambda path: denied.add(os.path.normcase(os.path.abspath(path)))


def test_unreadable_extra_walk_directory_reported(source, unreadable_dir):
    unreadable_dir(source / "plugins")
    selection = select(source, ["world"], ["*.json"])
    assert selection.unreadable == ((str(source / "plugins"), "Permission denied"),)
    assert "plugins/x/data.json" not in selection.extras


def test_extras_not_walked_without_extra_patterns(source, unreadable_dir):
    unreadable_dir(source / "plugins")
    assert select(source, ["world"]).unreadable == ()


def test_unreadable_world_top_level_reported(source, unreadable_dir):
    unreadable_dir(source / "world")
    selection = select(source, ["world"])
    assert selection.worlds == ("world",)
    assert selection.unreadable == ((str(source / "world"), "Permission denied"),)


@pytest.mark.parametrize("ignore, retain, path, ignored, retained", [
    (["session.lock"], [], "world/session.lock", True, False),
    (["/session.lock"], [], "world/session.lock", False, False),
    (["/session.lock"], [], "session.lock", True, False),
    ([], ["config/"], "config/a.txt", False, True),
    ([], ["*.log", "!keep.log"], "logs/keep.log", False, False),
    ([], ["*.log", "!keep.log"], "logs/latest.log", False, True),
    (["world/*.dat"], ["world/*.dat"], "world/level.dat", True, True),
    ([], ["World/level.dat"], "world/level.dat", False, False),
])
def test_path_patterns_gitignore_semantics(ignore, retain, path, ignored, retained):
    patterns = PathPatterns(ignore, retain)
    assert (patterns.ignored(path), patterns.retained(path)) == (ignored, retained)


def test_invalid_pattern_names_option():
    with pytest.raises(ValueError, match=r"^sync\.retain_patterns: "):
        compile_patterns("retain_patterns", ["ok", "!"])
