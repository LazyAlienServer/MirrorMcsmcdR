"""
Backs up the mirror world with the mirror's own PrimeBackup, through PrimeBackup's command line tool.

Nothing here touches MCDR. Paths of the main server are relative to the current working directory;
paths read from the mirror's files are relative to the mirror's MCDR directory.
"""
import json
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

import pathspec
from pathspec.patterns import GitWildMatchPattern
import psutil

from mirror_mcsmcdr.mcdr_config import CONFIG_FILE, MCDRConfigError, read_mcdr_config
from mirror_mcsmcdr.sync.history import TextRef
from mirror_mcsmcdr.sync.synchronizer import target_spelling

PRIME_BACKUP_ID = "prime_backup"
# The first version whose command line tool can make a backup.
MIN_PRIME_BACKUP_VERSION = (1, 13, 0)

# Same as MCDR's mcdreforged.constants.plugin_constant.
_PLUGIN_CONFIG_DIRECTORY = "config"
_PLUGIN_META_FILE = "mcdreforged.plugin.json"
_LINK_DIRECTORY_PLUGIN_FILE = "mcdreforged.linked_directory_plugin.json"
_PACKED_PLUGIN_SUFFIXES = (".mcdr", ".pyz")
_DISABLED_PLUGIN_SUFFIX = ".disabled"

# PrimeBackup's defaults (prime_backup.config) for keys its config file leaves out.
_DB_FILE_NAME = "prime_backup.db"
_DEFAULT_STORAGE_ROOT = "./pb_files"
_DEFAULT_SOURCE_ROOT = "./server"
_DEFAULT_TARGETS = ["world"]
_DEFAULT_IGNORE_PATTERNS = ["session.lock"]

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?")
# The CLI output is meant for humans, so anything unexpected counts as a failure.
_BACKUP_DONE = re.compile(r"^\[[^\]\n]*\] Create backup #(\d+) done", re.MULTILINE)
_OUTPUT_TAIL_LINES = 20
_VERSION_PROBE_TIMEOUT = 30


class BackupError(Exception):
    """
    Why there is no backup; ``reason`` names a translation below ``command.sync.backup.reason``.

    That translation is shown in game, so it must not use the values that reveal paths.
    Those go to the console as :attr:`detail`.
    """

    def __init__(self, reason: str, output: str = "", **kwargs: Any) -> None:
        """
        :param output: What the command line tool printed; empty if it did not run.
        :param kwargs: Values for the translation.
        """
        super().__init__(reason, kwargs)
        self.reason = reason
        self.kwargs = kwargs
        self.output = output

    @property
    def detail(self) -> str:
        """The translation values as ``key=value`` pairs, for the console only; translations among them are left out."""
        return ", ".join(f"{key}={value}" for key, value in self.kwargs.items() if not isinstance(value, TextRef))

    @property
    def output_tail(self) -> str:
        """The last lines of :attr:`output`."""
        return "\n".join(self.output.splitlines()[-_OUTPUT_TAIL_LINES:])


class BackupUnavailable(BackupError):
    """The backup cannot be made, so it is not attempted."""

    @classmethod
    def from_mcdr_config(cls, error: MCDRConfigError) -> "BackupUnavailable":
        """Make the error for a mirror MCDR config that cannot be read or holds something MCDR does not accept."""
        if error.error is None:
            return cls("mcdr_config_invalid", path=str(error.path), option=error.option)
        return cls("mcdr_config_unreadable", path=str(error.path), error=str(error.error))


class BackupFailed(BackupError):
    """The command line tool ran but did not report a backup."""


@dataclass(frozen=True)
class BackupWarning:
    """
    A setting of the mirror's PrimeBackup that keeps part of what the sync overwrites out of the backup.

    ``key`` names a translation below ``command.sync.backup.warning``. Its values may reveal paths, so it is for the console only.
    """

    key: str
    kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResolvedBackup:
    """Where the mirror's PrimeBackup is and what it backs up; all paths are absolute."""

    mcdr_path: str
    plugin_path: str
    plugin_version: str
    config_path: str
    backup_config: dict[str, Any]
    storage_path: str
    source_path: str
    targets: tuple[str, ...]
    paths: tuple[str, ...]


@dataclass(frozen=True)
class _PluginFile:
    plugin_id: Any
    version: Any
    runnable_path: Path


class MirrorBackup:
    """
    Finds the mirror's PrimeBackup and backs the mirror up with it, using its settings as they are.

    Nothing is cached: every call reads the mirror's files again.
    """

    def __init__(self, mcdr_path: Optional[str], ignore_patterns: Sequence[str], retain_patterns: Sequence[str], timeout: float) -> None:
        """
        :param mcdr_path: The mirror's MCDR directory; None for a plain server, which has none.
        :param ignore_patterns: The sync's ``ignore_patterns``; with ``retain_patterns``, the sync does not copy what they match.
        :param retain_patterns: The sync's ``retain_patterns``.
        :param timeout: Seconds a backup may take.
        :raises ValueError: ``timeout`` is not positive.
        """
        if timeout <= 0:
            raise ValueError("sync.backup.timeout must be positive")
        self.mcdr_path = mcdr_path
        self.sync_patterns = [*ignore_patterns, *retain_patterns]
        self._sync_specs = (pathspec.GitIgnoreSpec.from_lines(ignore_patterns), pathspec.GitIgnoreSpec.from_lines(retain_patterns))
        self.timeout = timeout

    def resolve(self, targets: Sequence[str], paths: Sequence[str]) -> ResolvedBackup:
        """
        Find the mirror's PrimeBackup: its plugin, its config, its storage and the directory it backs up.

        :param targets: The directories the sync copies into. Pass exactly those,
            so that what is backed up and checked is what gets overwritten.
        :param paths: What the sync copies into each target, relative and joined with "/".
        :raises BackupUnavailable: PrimeBackup cannot be found or its settings cannot be read.
        """
        if not self.mcdr_path:
            raise BackupUnavailable("plain_server")
        mcdr_path = Path(os.path.abspath(self.mcdr_path))
        if not mcdr_path.is_dir():
            raise BackupUnavailable("mcdr_path_not_found", path=str(mcdr_path))

        mcdr_config = self._read_mcdr_config(mcdr_path)
        plugin = self._find_plugin(mcdr_path, self._plugin_directories(mcdr_path, mcdr_config))
        plugin_config_path = mcdr_path / _PLUGIN_CONFIG_DIRECTORY / PRIME_BACKUP_ID / "config.json"
        plugin_config = self._read_plugin_config(plugin_config_path)

        storage_root = plugin_config.get("storage_root", _DEFAULT_STORAGE_ROOT)
        backup_config = plugin_config.get("backup", {})
        if not isinstance(storage_root, str):
            raise BackupUnavailable("pb_config_invalid", path=str(plugin_config_path), option="storage_root")
        if not isinstance(backup_config, dict):
            raise BackupUnavailable("pb_config_invalid", path=str(plugin_config_path), option="backup")
        storage_path = Path(os.path.abspath(mcdr_path / storage_root))
        if not (storage_path / _DB_FILE_NAME).is_file():
            raise BackupUnavailable("database_not_found", path=str(storage_path / _DB_FILE_NAME))
        source_path = self._source_path(mcdr_path, mcdr_config, backup_config, plugin_config_path)

        return ResolvedBackup(
            mcdr_path=str(mcdr_path),
            plugin_path=str(plugin.runnable_path),
            plugin_version=str(plugin.version),
            config_path=str(plugin_config_path),
            backup_config=backup_config,
            storage_path=str(storage_path),
            source_path=str(source_path),
            targets=tuple(targets),
            paths=tuple(paths),
        )

    @classmethod
    def _read_mcdr_config(cls, mcdr_path: Path) -> dict[str, Any]:
        try:
            return read_mcdr_config(mcdr_path / CONFIG_FILE)
        except MCDRConfigError as e:
            raise BackupUnavailable.from_mcdr_config(e) from e

    @staticmethod
    def _plugin_directories(mcdr_path: Path, mcdr_config: dict[str, Any]) -> list[Path]:
        directories = mcdr_config.get("plugin_directories", ["plugins"])
        # MCDR reads null as no plugin directory at all.
        if directories is None:
            directories = []
        if not isinstance(directories, list) or not all(isinstance(directory, str) for directory in directories):
            raise BackupUnavailable("mcdr_config_invalid", path=str(mcdr_path / CONFIG_FILE), option="plugin_directories")
        # MCDR drops duplicates as Paths, so "plugins" and "./plugins" are one directory.
        return list(dict.fromkeys(mcdr_path / directory for directory in directories))

    @classmethod
    def _find_plugin(cls, mcdr_path: Path, directories: list[Path]) -> _PluginFile:
        # Stopping at the first match would hide a duplicate.
        found: list[_PluginFile] = []
        for directory in directories:
            if not directory.is_dir():
                continue
            try:
                names = os.listdir(directory)
            except OSError as e:
                # Skipping it could hide a duplicate.
                raise BackupUnavailable("plugin_directory_unreadable", path=str(directory), error=str(e)) from e
            for name in names:
                plugin = cls._read_plugin(mcdr_path, directory / name)
                if plugin is None or plugin.plugin_id != PRIME_BACKUP_ID:
                    continue
                # The same plugin reached twice, e.g. through two spellings of one directory.
                if not any(_same_path(plugin.runnable_path, other.runnable_path) for other in found):
                    found.append(plugin)
        if not found:
            raise BackupUnavailable("plugin_not_found")
        if len(found) > 1:
            raise BackupUnavailable("plugin_duplicated", paths=", ".join(str(plugin.runnable_path) for plugin in found))
        plugin = found[0]
        if not _version_supported(plugin.version):
            raise BackupUnavailable("plugin_too_old", version=str(plugin.version), path=str(plugin.runnable_path))
        return plugin

    @staticmethod
    def _read_plugin(mcdr_path: Path, path: Path) -> Optional[_PluginFile]:
        """
        Read a plugin's metadata the way MCDR recognizes plugins (mcdreforged.plugin.plugin_factory).

        :return: None if MCDR would not load ``path`` as a packed or directory plugin, or its metadata cannot be read.
        """
        try:
            if path.is_file():
                # A ".disabled" file already fails the suffix check.
                suffix = path.name[path.name.rfind("."):] if "." in path.name else ""
                if suffix not in _PACKED_PLUGIN_SUFFIXES:
                    return None
                with zipfile.ZipFile(path) as archive, archive.open(_PLUGIN_META_FILE) as file:
                    meta = json.load(file)
                runnable_path = path
            elif path.is_dir() and not path.name.endswith(_DISABLED_PLUGIN_SUFFIX):
                # MCDR does not load a Python package as a directory plugin.
                if (path / "__init__.py").is_file():
                    return None
                if (path / _PLUGIN_META_FILE).is_file():
                    runnable_path = path
                elif (path / _LINK_DIRECTORY_PLUGIN_FILE).is_file():
                    with (path / _LINK_DIRECTORY_PLUGIN_FILE).open("r", encoding="utf8") as file:
                        link = json.load(file)
                    if not isinstance(link, dict) or not isinstance(link.get("target"), str):
                        return None
                    # MCDR resolves the target against its working directory.
                    runnable_path = Path(os.path.abspath(mcdr_path / link["target"]))
                else:
                    return None
                with (runnable_path / _PLUGIN_META_FILE).open("r", encoding="utf8") as file:
                    meta = json.load(file)
            else:
                return None
        except (OSError, ValueError, zipfile.BadZipFile, KeyError):
            # MCDR cannot load it either.
            return None
        if not isinstance(meta, dict):
            return None
        return _PluginFile(meta.get("id"), meta.get("version"), runnable_path)

    @staticmethod
    def _read_plugin_config(path: Path) -> dict[str, Any]:
        try:
            with path.open("r", encoding="utf8") as file:
                data = json.load(file)
        except (OSError, ValueError) as e:
            raise BackupUnavailable("pb_config_unreadable", path=str(path), error=str(e)) from e
        if not isinstance(data, dict):
            raise BackupUnavailable("pb_config_invalid", path=str(path), option="/")
        return data

    @staticmethod
    def _source_path(mcdr_path: Path, mcdr_config: dict[str, Any], backup_config: dict[str, Any], plugin_config_path: Path) -> Path:
        use_working_directory = backup_config.get("source_root_use_mcdr_working_directory", False)
        if not isinstance(use_working_directory, bool):
            raise BackupUnavailable("pb_config_invalid", path=str(plugin_config_path), option="backup.source_root_use_mcdr_working_directory")
        # The plugin reads this switch from the running MCDR; the command line tool ignores it.
        if use_working_directory:
            source_root = mcdr_config.get("working_directory", "server")
            if not isinstance(source_root, str):
                raise BackupUnavailable("mcdr_config_invalid", path=str(mcdr_path / CONFIG_FILE), option="working_directory")
        else:
            source_root = backup_config.get("source_root", _DEFAULT_SOURCE_ROOT)
            if not isinstance(source_root, str):
                raise BackupUnavailable("pb_config_invalid", path=str(plugin_config_path), option="backup.source_root")
        return Path(os.path.abspath(mcdr_path / source_root))

    def probe(self, resolved: ResolvedBackup) -> None:
        """
        Run PrimeBackup with ``--version``; this fails for an interpreter without PrimeBackup's dependencies.

        :raises BackupUnavailable: The command did not succeed.
        """
        code, output = _run([sys.executable, resolved.plugin_path, "--version"], resolved.mcdr_path, _VERSION_PROBE_TIMEOUT)
        if code != 0:
            raise BackupUnavailable("probe_failed", output=output, code=code)

    def warnings(self, resolved: ResolvedBackup) -> list[BackupWarning]:
        """
        List the mirror's PrimeBackup settings that keep part of what the sync overwrites out of the backup.

        The backup is made with those settings anyway; the warnings are what the operator has to be told first.

        :raises BackupUnavailable: A setting of the PrimeBackup config is invalid.
        """
        found: list[BackupWarning] = []
        if not resolved.targets or not resolved.paths:
            return found
        targets = [os.path.abspath(target) for target in resolved.targets]
        backed_up = [target for target in targets if _same_directory(target, resolved.source_path)]
        if not backed_up:
            found.append(BackupWarning("source_mismatch", {"source": resolved.source_path, "targets": ", ".join(targets)}))
        elif len(backed_up) < len(targets):
            found.append(BackupWarning("targets_not_backed_up", {"targets": ", ".join(target for target in targets if target not in backed_up)}))

        patterns = self._patterns(resolved, "targets", _DEFAULT_TARGETS)
        untargeted = self._untargeted_worlds(resolved, patterns)
        if untargeted:
            found.append(BackupWarning("worlds_not_targeted", {"worlds": ", ".join(untargeted), "targets": ", ".join(patterns)}))

        # Compared as strings: only an identical pattern is known to leave out the same files.
        pb_ignore = self._patterns(resolved, "ignore_patterns", _DEFAULT_IGNORE_PATTERNS)
        pb_ignored_files = self._patterns(resolved, "ignored_files", [])
        pb_retained = self._patterns(resolved, "retain_patterns", [])
        ignored = [pattern for pattern in [*pb_ignore, *pb_ignored_files] if pattern not in self.sync_patterns]
        if ignored:
            found.append(BackupWarning("ignored", {"patterns": ", ".join(ignored)}))
        retained = [pattern for pattern in pb_retained if pattern not in self.sync_patterns]
        if retained:
            found.append(BackupWarning("retained", {"patterns": ", ".join(retained)}))
        found += self._unbacked(resolved, backed_up, pb_ignore + pb_retained, pb_ignored_files)
        if resolved.backup_config.get("reuse_stat_unchanged_file", False):
            found.append(BackupWarning("reuse_stat_unchanged_file"))
        if resolved.backup_config.get("creation_skip_missing_file", False):
            found.append(BackupWarning("creation_skip_missing_file"))

        # The sync deletes what only the target has, which would include the backup storage.
        for path in (os.path.join(target, *path.split("/")) for target in targets for path in resolved.paths):
            if _is_inside(resolved.storage_path, path):
                found.append(BackupWarning("storage_in_world", {"storage": resolved.storage_path, "world": path}))
        return found

    @staticmethod
    def _patterns(resolved: ResolvedBackup, key: str, default: list[str]) -> list[str]:
        patterns = resolved.backup_config.get(key, default)
        if not isinstance(patterns, list) or not all(isinstance(pattern, str) for pattern in patterns):
            raise BackupUnavailable("pb_config_invalid", path=resolved.config_path, option=f"backup.{key}")
        return [pattern for pattern in patterns if pattern.strip()]

    @staticmethod
    def _untargeted_worlds(resolved: ResolvedBackup, patterns: list[str]) -> list[str]:
        """
        Return the top-level names of the synced paths that PrimeBackup's ``backup.targets`` does not select.

        PrimeBackup matches these gitignore patterns against the entries of its source directory.
        """
        try:
            spec = pathspec.GitIgnoreSpec.from_lines(patterns)
        except ValueError as e:
            raise BackupUnavailable("pb_config_invalid", path=resolved.config_path, option="backup.targets", error=str(e)) from e
        try:
            # Match the names as spelled on disk, also on case-insensitive file systems.
            entries = {os.path.normcase(entry): entry for entry in os.listdir(resolved.source_path)}
        except OSError:
            entries = {}
        names = dict.fromkeys(path.split("/")[0] for path in resolved.paths)
        return [name for name in names if not spec.match_file(entries.get(os.path.normcase(name), name))]

    def _unbacked(self, resolved: ResolvedBackup, targets: Sequence[str], pb_patterns: list[str], pb_ignored_files: list[str]) -> list[BackupWarning]:
        """
        Warn about existing target entries that a negation (``!``) in the sync's patterns brings back into the sync,
        while PrimeBackup still leaves them out.

        The string comparison misses these: a sync pattern equal to PrimeBackup's hides the warning, and a negation
        next to it makes the sync overwrite or delete part of what PrimeBackup does not back up.

        The walk follows the sync: from each synced path as the target spells it, down to where the sync's patterns
        stop it. PrimeBackup leaves an entry out if its patterns, or its legacy ``ignored_files`` by name, match the
        entry or a directory above it.

        :param targets: The targets PrimeBackup backs up.
        """
        # Compiled as in the sync's own specs, so escapes such as "!\#name" and trailing "\ " keep their meaning.
        negations = [(line, compiled) for line, compiled in zip(self.sync_patterns, map(GitWildMatchPattern, self.sync_patterns)) if compiled.include is False]
        if not negations:
            return []
        try:
            pb_spec = pathspec.GitIgnoreSpec.from_lines(pb_patterns)
        except ValueError as e:
            raise BackupUnavailable("pb_config_invalid", path=resolved.config_path, option="backup.ignore_patterns", error=str(e)) from e

        def pb_excluded(path: str) -> bool:
            parts = path.split("/")
            return any(
                pb_spec.match_file("/".join(parts[:depth])) or _ignored_by_name(parts[depth - 1], pb_ignored_files)
                for depth in range(1, len(parts) + 1)
            )

        # Only the part of the tree the negations can reach is walked: below the leading literal directories of an
        # anchored negation; everything if one may match at any depth.
        reaches = [_literal_root(line) for line, _ in negations]
        roots = None if None in reaches else [reach for reach in reaches if reach is not None]

        def reachable(path: str) -> bool:
            return roots is None or any(root == path or root.startswith(path + "/") or path.startswith(root + "/") for root in roots)

        unbacked: dict[str, list[str]] = {}
        for target in targets:
            pending = []
            for synced in resolved.paths:
                try:
                    spelled = target_spelling(target, synced)
                    if reachable(spelled):
                        pending.append(spelled)
                except OSError:
                    # The sync stops at the same directory.
                    pass
            while pending:
                path = pending.pop()
                full_path = os.path.join(target, *path.split("/"))
                if not os.path.lexists(full_path) or _excluded(self._sync_specs, path):
                    continue
                negation = next((line for line, compiled in negations if compiled.match_file(path) is not None), None)
                if negation is not None and pb_excluded(path):
                    unbacked.setdefault(negation, []).append(full_path)
                elif os.path.isdir(full_path) and not os.path.islink(full_path):
                    try:
                        pending += [child for child in (f"{path}/{name}" for name in os.listdir(full_path)) if reachable(child)]
                    except OSError:
                        # The sync cannot list it either, and stops there.
                        pass
        return [BackupWarning("unbacked", {"pattern": pattern, "count": len(paths), "paths": ", ".join(paths)}) for pattern, paths in unbacked.items()]

    def has_existing_path(self, resolved: ResolvedBackup) -> bool:
        """Whether a target already holds one of the paths; if none does, the sync overwrites nothing."""
        return any(os.path.lexists(os.path.join(target, *path.split("/"))) for target in resolved.targets for path in resolved.paths)

    def make(self, resolved: ResolvedBackup, operator: str) -> int:
        """
        Make a backup with the mirror's PrimeBackup, as it is configured.

        :param operator: Who started the sync; it goes into the backup comment.
        :return: The id of the new backup.
        :raises BackupFailed: The command line tool failed, timed out or did not report exactly one backup.
        """
        command = [
            sys.executable, resolved.plugin_path,
            "-d", resolved.storage_path,
            "-c", resolved.config_path,
            "make", "-s", resolved.source_path,
            f"MirrorMcsmcdR pre-sync by {operator}",
        ]
        code, output = _run(command, resolved.mcdr_path, self.timeout)
        return _parse_make_output(code, output)


def _parse_make_output(code: int, output: str) -> int:
    """
    Check the result of ``make``: it must succeed and name exactly one backup.

    :return: The id of the backup.
    :raises BackupFailed: The command failed or the output does not name exactly one backup.
    """
    if code != 0:
        raise BackupFailed("exit_code", output=output, code=code)
    ids = set(_BACKUP_DONE.findall(output))
    if not ids:
        raise BackupFailed("no_backup_id", output=output)
    if len(ids) > 1:
        raise BackupFailed("backup_id_mismatch", output=output, ids=", ".join(sorted(ids)))
    return int(ids.pop())


def _literal_root(negation: str) -> Optional[str]:
    """
    The leading literal directories of an anchored negation, joined with "/"; None if it may match at any depth or
    starts with a wildcard.
    """
    # Trailing whitespace is dropped, as pathspec does; an escaped one leaves a "\" and ends the literal part.
    body = negation[1:].rstrip().rstrip("/")
    if "/" not in body:
        return None
    leading = []
    for part in body.lstrip("/").split("/"):
        if not part or any(char in part for char in "*?[\\"):
            break
        leading.append(part)
    return "/".join(leading) or None


def _excluded(specs: Sequence[pathspec.GitIgnoreSpec], path: str) -> bool:
    """Whether one of ``specs`` matches ``path`` itself."""
    return any(spec.match_file(path) for spec in specs)


def _ignored_by_name(name: str, ignored_files: list[str]) -> bool:
    """Whether PrimeBackup's legacy ``backup.ignored_files`` leaves out an entry named ``name``: by exact name, ``*suffix`` or ``prefix*``."""
    return any(
        name == item or (item.startswith("*") and name.endswith(item[1:])) or (item.endswith("*") and name.startswith(item[:-1]))
        for item in ignored_files
    )


def _run(command: list[str], cwd: str, timeout: float) -> tuple[int, str]:
    """
    Run ``command`` without a console window and return its exit code and merged output.

    On timeout, the process and every process it started are killed before this returns.

    :raises BackupFailed: The command could not be started or timed out.
    """
    environment = dict(os.environ, PYTHONIOENCODING="utf8")
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NO_WINDOW
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=environment,
            creationflags=creationflags,
        )
    except OSError as e:
        raise BackupFailed("launch", error=str(e)) from e
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        output, _ = process.communicate()
        raise BackupFailed("timeout", output=output.decode("utf8", errors="replace"), timeout=timeout)
    except BaseException:
        _kill_tree(process)
        raise
    return process.returncode, output.decode("utf8", errors="replace")


def _kill_tree(process: "subprocess.Popen[bytes]") -> None:
    """Kill ``process`` and all its descendants, then wait for them."""
    # On Windows, a venv interpreter is a launcher that runs the real interpreter as its child.
    try:
        children = psutil.Process(process.pid).children(recursive=True)
    except psutil.Error:
        children = []
    for child in children:
        try:
            child.kill()
        except psutil.Error:
            pass
    process.kill()
    psutil.wait_procs(children)
    process.wait()


def _version_supported(version: Any) -> bool:
    match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        return False
    core = tuple(int(part) for part in match.group(1, 2, 3))
    # A pre-release comes before its release.
    return core > MIN_PRIME_BACKUP_VERSION or (core == MIN_PRIME_BACKUP_VERSION and match.group(4) is None)


def _same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _same_directory(a: str, b: str) -> bool:
    """Whether two directories are the same; directories that do not exist yet are compared by normalized real path."""
    if os.path.exists(a) and os.path.exists(b):
        return os.path.samefile(a, b)
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _is_inside(path: str, directory: str) -> bool:
    """Whether ``path`` is ``directory`` or below it, with links resolved."""
    path, directory = (os.path.normcase(os.path.realpath(p)) for p in (path, directory))
    try:
        return os.path.commonpath([path, directory]) == directory
    except ValueError:
        # The paths are on different drives.
        return False
