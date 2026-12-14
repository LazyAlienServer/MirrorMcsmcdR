import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Sequence

import xxhash

from mirror_mcsmcdr.config.synchronize_config import MissingConfig
from mirror_mcsmcdr.sync.history import SyncStats
from mirror_mcsmcdr.sync.selection import PathPatterns, Selection, Selector


@dataclass(frozen=True)
class MissingPath:
    """A path the config names that does not exist; ``kind`` selects the message ``command.sync.missing.<kind>``."""

    kind: str
    kwargs: dict[str, str]


@dataclass(frozen=True)
class SyncPlan:
    """What a sync copies where, settled before the mirror is stopped."""

    source: str
    selection: Selection
    targets: tuple[str, ...]
    created: tuple[str, ...]
    refused: tuple[MissingPath, ...]
    skipped: tuple[MissingPath, ...]

    @property
    def existing_targets(self) -> tuple[str, ...]:
        """The targets the sync overwrites, as opposed to those it makes."""
        return tuple(target for target in self.targets if target not in self.created)

    @property
    def empty(self) -> bool:
        """Whether what was skipped leaves nothing to copy."""
        return not self.targets or not self.selection.paths


class SourceVanished(Exception):
    """A selected source path was gone when it was to be copied; copying it would have emptied the target."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


class TargetAppeared(Exception):
    """A target the plan creates already existed when it was to be created; it was not backed up."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


class PathsClash(Exception):
    """An extra path became a file on one side and a directory on the other after the plan was made."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        super().__init__(pairs)
        self.pairs = pairs


class ClassicWorldSynchronizer:
    """Copies the selected world and extra paths from a source directory into target directories."""

    def __init__(self, world: Sequence[str], extra_patterns: Sequence[str], missing: MissingConfig, concurrency: int, ignore_patterns: Sequence[str], retain_patterns: Sequence[str]) -> None:
        """:raises ValueError: A pattern is invalid or concurrency is not positive."""
        if concurrency <= 0:
            raise ValueError("sync.concurrency must be positive")
        self.selector = Selector(world, extra_patterns)
        self.paths = PathPatterns(ignore_patterns, retain_patterns)
        self.missing = missing
        self.concurrency = concurrency
    

    def _get_md5(self, filename: str) -> bytes:
        """Return the xxHash128 digest of a file (not MD5, despite the name)."""
        m = xxhash.xxh128()
        with open(filename, "rb") as file:
            data = file.read(1000000)
            m.update(data)
            while data:
                data = file.read(1000000)
                m.update(data)
            file.close()
        return m.digest()


    def _copy_if_changed(self, src_file: str, dst_file: str) -> bool:
        """Copy a file unless the destination has the same content; return whether it copied."""
        if os.path.exists(dst_file) and self._get_md5(src_file) == self._get_md5(dst_file):
            return False
        shutil.copyfile(src_file, dst_file)
        return True


    def plan(self, source: str, target_paths: Sequence[str]) -> SyncPlan:
        """Select what to copy, and decide by ``sync.missing`` what to do about each path that is not there."""
        source = os.path.normpath(source)
        selection = self.selector.select(source)
        refused: list[MissingPath] = []
        skipped: list[MissingPath] = []

        def judge(refuse: bool, kind: str, **kwargs: str) -> None:
            (refused if refuse else skipped).append(MissingPath(kind, kwargs))

        for pattern in selection.missing_worlds:
            judge(self.missing.source_world == "refuse", "source_world", pattern=pattern, source=source)
        for pattern in selection.missing_extras:
            judge(self.missing.extra_pattern == "refuse", "extra_pattern", pattern=pattern, source=source)
        targets: list[str] = []
        created: list[str] = []
        for target in (os.path.normpath(path) for path in target_paths):
            # Each is judged on its own; only one that is really the same directory as another, e.g. through a link,
            # is synced once.
            if os.path.isdir(target):
                if any(_same_directory(target, other) for other in targets if other not in created):
                    continue
                targets.append(target)
                if self.missing.target_world == "refuse":
                    for world in selection.worlds:
                        if not os.path.isdir(_join(target, world)):
                            refused.append(MissingPath("target_world", {"path": _join(target, world)}))
            elif os.path.lexists(target):
                refused.append(MissingPath("target_not_directory", {"path": target}))
            elif self.missing.target == "create":
                if any(os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(other)) for other in created):
                    continue
                # Create only the last component, so that a mistyped path does not create a whole tree.
                if os.path.isdir(os.path.dirname(os.path.abspath(target))):
                    targets.append(target)
                    created.append(target)
                else:
                    refused.append(MissingPath("target_parent", {"path": target}))
            else:
                judge(self.missing.target == "refuse", "target", path=target)
        return SyncPlan(source, selection, tuple(targets), tuple(created), tuple(refused), tuple(skipped))

    def overlapping(self, source: str, target_paths: Sequence[str], paths: Sequence[str]) -> list[tuple[str, str]]:
        """
        Return the pairs of a selected source path and a target path that are the same, or one inside the other.

        Syncing such a pair would delete or overwrite the files it copies from.
        """
        sources = [_join(source, path) for path in paths]
        targets = [_join(target, path) for target in target_paths for path in paths]
        return [(source_path, target_path) for source_path in sources for target_path in targets if _overlap(source_path, target_path)]

    def nested_targets(self, target_paths: Sequence[str], paths: Sequence[str]) -> list[tuple[str, str]]:
        """
        Return the pairs of selected paths in two targets that are the same, or one inside the other.

        Syncing one target would then delete or overwrite what the sync copies into the other.
        """
        found = []
        for index, first in enumerate(target_paths):
            for second in target_paths[index + 1:]:
                found += [
                    (_join(first, a), _join(second, b)) for a in paths for b in paths if _overlap(_join(first, a), _join(second, b))
                ]
        return found

    def clashing(self, source: str, target_paths: Sequence[str], extras: Sequence[str]) -> list[tuple[str, str]]:
        """
        Return the pairs of a source extra path and what blocks it in a target.

        A pair blocks when the target has a file where the source has a directory, or the other way round.
        Replacing it would delete what the sync was not told to touch.
        Worlds are not checked, as the sync owns them, and neither are retained or ignored paths.
        """
        found = []
        for path in extras:
            if self.paths.retained(path) or self.paths.ignored(path):
                continue
            is_dir = os.path.isdir(_join(source, path))
            for target in target_paths:
                if not os.path.isdir(target):
                    continue
                parts = path.split("/")
                for depth in range(1, len(parts) + 1):
                    target_path = _join(target, "/".join(parts[:depth]))
                    if not os.path.lexists(target_path):
                        break
                    if os.path.isdir(target_path) != (is_dir if depth == len(parts) else True):
                        found.append((_join(source, path), target_path))
                        break
        return found

    def revalidate(self, plan: SyncPlan) -> None:
        """
        Check again, right before anything is copied, what the plan settled before the mirror was stopped, and make
        the targets it creates.

        Only what would make the copy destroy data is checked; the mirror was stopped and may have been backed up since.

        :raises SourceVanished: A selected source path is gone; copying would empty it in the target.
        :raises TargetAppeared: A target to create exists already; nothing backed it up.
        :raises PathsClash: See :meth:`clashing`.
        """
        worlds = set(plan.selection.worlds)
        for path in plan.selection.paths:
            self._check_source(plan, path, worlds)
        created = []
        try:
            for target_path in plan.created:
                try:
                    os.mkdir(target_path)
                except FileExistsError as e:
                    raise TargetAppeared(target_path) from e
                created.append(target_path)
            clashing = self.clashing(plan.source, plan.targets, plan.selection.extras)
            if clashing:
                raise PathsClash(clashing)
        except (TargetAppeared, PathsClash):
            # Left behind, an empty target would be refused next time as a target without the worlds.
            for target_path in created:
                try:
                    os.rmdir(target_path)
                except OSError:
                    # Something was put into it meanwhile.
                    pass
            raise

    @staticmethod
    def _check_source(plan: SyncPlan, path: str, worlds: set[str]) -> None:
        source_path = _join(plan.source, path)
        if not (os.path.isdir(source_path) if path in worlds else os.path.lexists(source_path)):
            raise SourceVanished(source_path)

    def sync(self, plan: SyncPlan, on_kept: Callable[[str], None]) -> SyncStats:
        """
        Revalidate the plan, then copy it into every target.

        :param on_kept: Called with each target directory that a source file does not replace, because it holds
            retained content.
        :return: What was copied and deleted; the skipped paths of the plan are left to the caller.
        :raises SourceVanished, PathsClash, TargetAppeared: See :meth:`revalidate`.
        """
        self.revalidate(plan)
        copied = deleted_files = deleted_dirs = 0
        worlds = set(plan.selection.worlds)
        for target_path in plan.targets:
            run = _TargetRun(on_kept)
            for path in plan.selection.paths:
                # Copying an earlier target takes a while.
                self._check_source(plan, path, worlds)
                target_rel = target_spelling(target_path, path)
                parent = target_rel.rpartition("/")[0]
                target_dir = _join(target_path, parent) if parent else target_path
                # Retained and ignored paths need no parent; a world's parent is the target itself.
                if path not in worlds and not self._left_alone(path, target_rel):
                    os.makedirs(target_dir, exist_ok=True)
                self._sync_entry(plan.source, target_path, path, target_rel, run)
            with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                changed = executor.map(
                    self._copy_if_changed,
                    [_join(plan.source, path) for path, _ in run.copies],
                    [_join(target_path, path) for _, path in run.copies],
                )
                copied += sum(changed)
            deleted_files += run.deleted_files
            deleted_dirs += run.deleted_dirs

        return SyncStats(copied=copied, deleted_files=deleted_files, deleted_dirs=deleted_dirs)

    def _left_alone(self, path: str, target_path: str) -> bool:
        """Whether the patterns retain or ignore the entry, by its source path or by its name in the target."""
        return any(self.paths.retained(p) or self.paths.ignored(p) for p in (path, target_path))

    def _sync_entry(self, source: str, target: str, path: str, target_path: str, run: "_TargetRun") -> None:
        """
        Make ``path`` in ``target`` what it is in ``source``, except for what the patterns leave alone.

        ``target_path`` is the same entry as the target names it; it differs from ``path`` only in letter case, where
        the file system ignores case. An entry is retained or ignored if either name matches, as in PrimeBackup, and
        retained wins over ignored.
        Directories are created and paths only the target has are deleted immediately.
        The files to compare and copy are collected into ``run`` as (source path, target path), so that they can be
        copied in parallel. A target directory holding retained content is not replaced by a source file, as retained
        content wins in PrimeBackup; it is reported to ``run``.
        """
        if self.paths.retained(path) or self.paths.retained(target_path):
            return
        if self.paths.ignored(path) or self.paths.ignored(target_path):
            self._remove(target, target_path, run)
            return
        src, dst = _join(source, path), _join(target, target_path)
        if not os.path.isdir(src):
            if os.path.isdir(dst) and not os.path.islink(dst):
                if self._holds_retained(target, target_path):
                    run.on_kept(dst)
                    return
                self._remove(target, target_path, run)
            run.copies.append((path, target_path))
            return
        if os.path.lexists(dst) and not os.path.isdir(dst):
            os.remove(dst)
            run.deleted_files += 1
        os.makedirs(dst, exist_ok=True)
        names = os.listdir(src)
        found = os.listdir(dst)
        actual = _target_names(dst, names, found)
        for name in set(found).difference(names, actual.values()):
            self._remove(target, f"{target_path}/{name}", run)
        for name in names:
            self._sync_entry(source, target, f"{path}/{name}", f"{target_path}/{actual.get(name, name)}", run)

    def _holds_retained(self, root: str, path: str) -> bool:
        """Whether the directory ``path`` in ``root`` holds a retained entry at any depth; links are not followed."""
        for name in os.listdir(_join(root, path)):
            entry = f"{path}/{name}"
            if self.paths.retained(entry):
                return True
            full_path = _join(root, entry)
            if os.path.isdir(full_path) and not os.path.islink(full_path) and self._holds_retained(root, entry):
                return True
        return False

    def _remove(self, root: str, path: str, run: "_TargetRun") -> None:
        """Delete ``path`` in ``root``, except retained paths; a directory that still holds one is kept."""
        if self.paths.retained(path):
            return
        full_path = _join(root, path)
        if os.path.isdir(full_path) and not os.path.islink(full_path):
            for name in os.listdir(full_path):
                self._remove(root, f"{path}/{name}", run)
            if not os.listdir(full_path):
                os.rmdir(full_path)
                run.deleted_dirs += 1
        elif os.path.lexists(full_path):
            os.remove(full_path)
            run.deleted_files += 1


@dataclass
class _TargetRun:
    """What a sync collects while it walks one target."""

    on_kept: Callable[[str], None]
    copies: list[tuple[str, str]] = field(default_factory=list)
    deleted_files: int = 0
    deleted_dirs: int = 0


def _join(root: str, path: str) -> str:
    """Join a ``/``-separated relative path to ``root`` with the separator of this platform."""
    return os.path.join(root, *path.split("/"))


def target_spelling(root: str, path: str) -> str:
    """``path`` with each component spelled as ``root`` names it, which differs only in letter case; see :func:`_target_names`."""
    actual = []
    directory = root
    for name in path.split("/"):
        try:
            found = os.listdir(directory) if os.path.isdir(directory) else []
        except OSError:
            # Where the file system ignores case, the name the target uses cannot be told without the listing.
            if sys.platform in ("win32", "darwin"):
                raise
            # A directory may allow passing through but not listing; on Linux, names are exact anyway.
            found = []
        name = _target_names(directory, [name], found).get(name, name)
        actual.append(name)
        directory = os.path.join(directory, name)
    return "/".join(actual)


def _target_names(directory: str, names: Sequence[str], found: Sequence[str]) -> dict[str, str]:
    """
    Map each of ``names`` to the entry of ``directory`` that is the same file under a name differing in letter case.

    That happens only where the file system ignores case, as on Windows and macOS; elsewhere such names are different files.

    :param found: The entries of ``directory``.
    """
    by_folded: dict[str, list[str]] = {}
    present = set(found)
    for entry in found:
        by_folded.setdefault(entry.casefold(), []).append(entry)
    actual = {}
    for name in names:
        if name in present:
            continue
        for entry in by_folded.get(name.casefold(), ()):
            try:
                if os.path.samefile(os.path.join(directory, name), os.path.join(directory, entry)):
                    actual[name] = entry
                    break
            except OSError:
                continue
    return actual


def _same_directory(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _overlap(a: str, b: str) -> bool:
    """Whether ``a`` and ``b`` are the same path or one is inside the other, with links resolved."""
    a, b = (os.path.normcase(os.path.realpath(path)) for path in (a, b))
    try:
        return os.path.commonpath([a, b]) in (a, b)
    except ValueError:
        # The paths are on different drives.
        return False
