import datetime
import os
import time
from contextlib import contextmanager
from dataclasses import replace
from threading import Event, Lock
from typing import Any, Callable, Iterator, Optional, Pattern

from mcdreforged.api.all import CommandSource, PluginServerInterface, RTextBase

from mirror_mcsmcdr.config.command_config import SaveWorldConfig
from mirror_mcsmcdr.mcdr_config import MCDRConfigError
from mirror_mcsmcdr.runtime import MirrorRuntime, sync_source, sync_targets
from mirror_mcsmcdr.sync.history import SyncRecord, SyncStatus, TextRef
from mirror_mcsmcdr.sync.backup import BackupError, BackupFailed, BackupUnavailable, MirrorBackup
from mirror_mcsmcdr.sync.synchronizer import MissingPath, PathsClash, SourceVanished, SyncPlan, TargetAppeared
from mirror_mcsmcdr.text_utils import Translator, detail_lines, refusal_lines, render, stats_text, status_key
from mirror_mcsmcdr.server import Action, ScreenError, ServerState, StatusSnapshot, WaitEnd


class _SyncRefused(Exception):
    """The sync stopped for a reason that has already been reported; the sync is recorded as failed."""

    def __init__(self, reason: TextRef) -> None:
        super().__init__(reason.key)
        self.reason = reason


def backup_error_ref(error: BackupError) -> TextRef:
    """Why there is no backup, in words that may be shown in game."""
    return TextRef(f"command.sync.backup.reason.{error.reason}", error.kwargs)


def describe_backup_error(tr: Translator, error: BackupError) -> RTextBase:
    """Say why there is no backup, in words that may be shown in game."""
    return render(tr, backup_error_ref(error))


def backup_error_console_lines(tr: Translator, error: BackupError) -> list[RTextBase]:
    """Return what only the console may see of ``error``: the paths it names and what the command line tool printed."""
    lines = []
    if error.detail:
        lines.append(tr("command.sync.backup.detail", title=False, detail=error.detail))
    if error.output:
        lines.append(tr("command.sync.backup.output", title=False, output=error.output_tail))
    return lines


def format_duration(seconds: float) -> str:
    """Format as ``SS.ss`` below one minute, otherwise as ``[HH:]MM:SS``."""
    if seconds < 60:
        return f"{seconds:05.2f}"
    minutes, seconds_left = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds_left:02d}"
    return f"{minutes:02d}:{seconds_left:02d}"


def _shown_reason(error: Exception) -> str:
    """
    Return what the history keeps of an unexpected error.

    The history is shown in game, so this must not contain a path: only the error type,
    plus the OS error message for a failed file operation. The whole error goes to the console.
    """
    if isinstance(error, OSError) and error.strerror:
        return f"{type(error).__name__}: {error.strerror}"
    return type(error).__name__


class SaveWorldWaiter:
    """Lets a sync wait until the server output reports that the world has been saved."""

    def __init__(self) -> None:
        self._pattern: Optional[Pattern[str]] = None
        self._saved = Event()

    @contextmanager
    def watch(self, pattern: Pattern[str]) -> Iterator[Event]:
        self._saved.clear()
        self._pattern = pattern
        try:
            yield self._saved
        finally:
            self._pattern = None

    def on_server_output(self, content: str) -> None:
        """Feed one line of server output."""
        pattern = self._pattern
        if pattern is not None and pattern.match(content):
            self._saved.set()


class SyncWorkflow:
    """
    Synchronizes the world of the source server to the mirror server.

    Code that uses or replaces a runtime for syncing, or starts the mirror by hand, must :meth:`hold` the workflow while doing so.
    This keeps syncs from overlapping, keeps a reload from replacing the runtime during a sync,
    and keeps a manual start from launching the mirror while a sync stops it, copies into it or restarts it.
    """

    def __init__(self, server: PluginServerInterface, tr: Translator) -> None:
        self._server = server
        self._tr = tr
        self._lock = Lock()
        self._save_waiter = SaveWorldWaiter()

    def on_server_output(self, content: str) -> None:
        """Feed one line of server output, to detect the end of a world save."""
        self._save_waiter.on_server_output(content)

    @contextmanager
    def hold(self) -> Iterator[bool]:
        """Claim the workflow without blocking; yield False if it is already held."""
        acquired = self._lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:
                self._lock.release()

    def run(self, runtime: MirrorRuntime, source: CommandSource, operator: str, on_server_stopped: Callable[[], None]) -> None:
        """
        Run a sync and record its result in the history; the caller must :meth:`hold` the workflow.

        :param on_server_stopped: Called once a running mirror server has been stopped for this sync.
            The caller must then start it again, whatever happens to the sync afterwards.
            An MCDR that ran without a server is made to exit without this call, since there is nothing to restart.
        """
        started_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        record: Optional[SyncRecord] = None
        backup_id: Optional[int] = None
        try:
            targets = self._targets(runtime)
            source_path = sync_source(runtime.config, self._server.get_mcdr_config()["working_directory"])
            plan = self._plan(runtime, source_path, targets)
            if not self._ensure_server_closed(runtime, source, on_server_stopped):
                return
            if runtime.backup is not None:
                backup_id = self._back_up(runtime.backup, plan, operator)
                if backup_id is not None:
                    self._server.broadcast(self._tr("command.sync.backup.done", backup_id=backup_id))
            record = self._sync_world(runtime, plan, started_at, operator, backup_id)
        except _SyncRefused as e:
            record = SyncRecord(started_at, operator, SyncStatus.FAILED, reason=e.reason, backup_id=backup_id)
        except Exception as e:
            self._server.broadcast(self._tr("command.sync.error"))
            if isinstance(e, OSError):
                # The trace would only point at the copy loop.
                self._server.logger.error(f"{type(e).__name__}: {e}")
            else:
                self._server.logger.error(e, exc_info=e)
            record = SyncRecord(started_at, operator, SyncStatus.FAILED, exception=_shown_reason(e), backup_id=backup_id)
        finally:
            if record is not None:
                try:
                    runtime.history.append(record)
                except OSError as e:
                    self._server.logger.error(e, exc_info=e)
                    self._server.broadcast(self._tr("command.history.write_failed"))

    def _targets(self, runtime: MirrorRuntime) -> list[str]:
        """
        Return the directories the sync copies into, settled before the mirror is stopped.

        :raises _SyncRefused: The targets cannot be determined.
        """
        try:
            return sync_targets(runtime.config)
        except MCDRConfigError as e:
            refusal = self._announce("command.sync.fail.target")
            # It names a path, so console only.
            self._server.logger.warning(str(e))
            raise refusal from e

    def _plan(self, runtime: MirrorRuntime, source_path: str, targets: list[str]) -> SyncPlan:
        """
        Settle what to copy where, before the mirror is stopped.

        Refuse a sync that misses a required path, would destroy what it copies from,
        or would delete what it was not told to touch. Also report what is skipped, as only now is it known.

        :raises _SyncRefused: The sync is refused.
        """
        plan = runtime.world_sync.plan(source_path, targets)
        unreadable = plan.selection.unreadable
        if unreadable:
            # Missing or selected paths cannot be told apart from unreadable ones.
            refusal = self._announce("command.sync.fail.source_unreadable", count=len(unreadable))
            for path, reason in unreadable:
                self._server.logger.warning(self._tr("command.sync.fail.source_unreadable_path", title=False, path=path, reason=reason))
            raise refusal
        for name in plan.selection.world_files:
            self._server.logger.warning(self._tr("command.sync.world_file", title=False, path=os.path.join(plan.source, name)))
        if plan.refused:
            refusal = self._announce("command.sync.fail.missing", count=len(plan.refused))
            self._log_missing(plan.refused)
            raise refusal
        overlapping = runtime.world_sync.overlapping(plan.source, plan.targets, plan.selection.paths)
        if overlapping:
            refusal = self._announce("command.sync.fail.overlap")
            for source_world, target_world in overlapping:
                self._server.logger.warning(self._tr("command.sync.fail.overlap_path", title=False, source=source_world, target=target_world))
            raise refusal
        nested = runtime.world_sync.nested_targets(plan.targets, plan.selection.paths)
        if nested:
            refusal = self._announce("command.sync.fail.target_overlap")
            for first, second in nested:
                self._server.logger.warning(self._tr("command.sync.fail.target_overlap_path", title=False, a=first, b=second))
            raise refusal
        clashing = runtime.world_sync.clashing(plan.source, plan.targets, plan.selection.extras)
        if clashing:
            raise self._refuse_clash(clashing)
        if plan.empty:
            # An empty sync would look like one that found nothing changed.
            refusal = self._announce("command.sync.fail.nothing")
            self._log_missing(plan.skipped)
            raise refusal
        if plan.skipped:
            self._server.broadcast(self._tr("command.sync.skipped", count=len(plan.skipped)))
            self._log_missing(plan.skipped)
        return plan

    def _refuse_clash(self, clashing: list[tuple[str, str]]) -> "_SyncRefused":
        """Report the extra paths that are a file on one side and a directory on the other, and return what to raise."""
        refusal = self._announce("command.sync.fail.clash", count=len(clashing))
        for source_entry, target_entry in clashing:
            self._server.logger.warning(self._tr("command.sync.fail.clash_path", title=False, source=source_entry, target=target_entry))
        return refusal

    def _announce(self, key: str, **kwargs: Any) -> "_SyncRefused":
        """Broadcast why the sync is refused and return what to raise; the history keeps the reason as a translation."""
        self._server.broadcast(self._tr(key, **kwargs))
        return _SyncRefused(TextRef(key, kwargs))

    def _log_missing(self, missing: tuple[MissingPath, ...]) -> None:
        # They name paths, so console only.
        for item in missing:
            self._server.logger.warning(self._tr(f"command.sync.missing.{item.kind}", title=False, **item.kwargs))

    def _ensure_server_closed(self, runtime: MirrorRuntime, source: CommandSource, on_server_stopped: Callable[[], None]) -> bool:
        """
        Make sure the mirror is not running, stopping it if the config allows.

        :return: Whether the sync may proceed.
        """
        config = runtime.config.command.action.sync
        if not config.ensure_server_closed:
            return True
        controller = runtime.controller
        # Scan as well: a mirror started without the plugin knowing would have its files changed under it.
        snapshot = controller.status(scan=True)
        if snapshot.safe_to_modify():
            return True
        restart = snapshot.is_exactly(ServerState.RUNNING)
        exit_mcdr = snapshot.is_exactly(ServerState.MCDR_ONLY)
        if not ((restart and config.auto_server_restart) or (exit_mcdr and config.auto_mcdr_stop)):
            if snapshot.evidence.empty:
                source.reply(self._tr("command.sync.fail.unsupported"))
            else:
                for line in refusal_lines(self._tr, "sync", snapshot):
                    source.reply(line)
            return False

        self._server.broadcast(self._tr(f"command.sync.auto_restart.{'restarting' if restart else 'exiting'}"))
        result = controller.execute(Action.STOP)
        snapshot = result.snapshot
        if result.accepted:
            action = runtime.config.command.action
            waited = controller.wait_until(
                StatusSnapshot.safe_to_modify,
                timeout=action.stop.timeout,
                interval=action.check_status_interval,
                # Give up on an unknown state: a listener the plugin did not start does not go away by waiting.
                # A panel reports a busy instance as unknown only for a while, so keep waiting then.
                give_up=lambda status: status.state is ServerState.UNKNOWN and status.evidence.panel_state is None,
            )
            snapshot = waited.snapshot
            if waited.end is WaitEnd.REACHED:
                if restart:
                    on_server_stopped()
                # A terminal adopted whole stays open after the mirror ends; a manual start in it would race the copy.
                try:
                    errors = controller.close_terminal()
                except ScreenError as error:
                    # Raised while looking at the terminal; the mirror has stopped all the same.
                    errors = [error]
                for close_error in errors:
                    self._server.logger.warning(self._tr("command.stop.close_failed", title=False, e=close_error))
                return True
        self._server.broadcast(self._tr("command.sync.auto_restart.fail", status=self._tr(status_key(snapshot), title=False)))
        for line in detail_lines(self._tr, snapshot):
            source.reply(line)
        return False

    def _back_up(self, backup: MirrorBackup, plan: SyncPlan, operator: str) -> Optional[int]:
        """
        Back the mirror up with its PrimeBackup, located again from scratch: nothing found earlier is trusted.

        Only what the plan overwrites is backed up and checked: its existing targets and the paths it copies into them.

        :return: The id of the backup; None if no target holds any of the paths yet.
        :raises _SyncRefused: There is no backup, so there must be no sync.
        """
        try:
            resolved = backup.resolve(plan.existing_targets, plan.selection.paths)
            if not backup.has_existing_path(resolved):
                self._server.broadcast(self._tr("command.sync.backup.skipped"))
                return None
            self._server.broadcast(self._tr("command.sync.backup.start"))
            return backup.make(resolved, operator)
        except BackupError as e:
            raise self._refuse("failed" if isinstance(e, BackupFailed) else "unavailable", e) from e

    def _ensure_stopped(self, runtime: MirrorRuntime) -> None:
        """:raises BackupUnavailable: The mirror is not stopped."""
        snapshot = runtime.controller.status(scan=True)
        if not snapshot.safe_to_modify():
            raise BackupUnavailable("mirror_not_stopped", status=TextRef(status_key(snapshot)))

    def _refuse(self, kind: str, error: BackupError) -> "_SyncRefused":
        """Report why the sync stops at the backup and return what to raise for it."""
        reason = describe_backup_error(self._tr, error)
        self._server.broadcast(self._tr(f"command.sync.backup.{kind}", reason=reason))
        for line in backup_error_console_lines(self._tr, error):
            self._server.logger.warning(line)
        return _SyncRefused(backup_error_ref(error))

    def _sync_world(self, runtime: MirrorRuntime, plan: SyncPlan, started_at: str, operator: str, backup_id: Optional[int]) -> SyncRecord:
        """
        Save the source world and copy it to the mirror.

        :raises _SyncRefused: The mirror started meanwhile, or the plan no longer holds: a source path vanished, an
            extra path changed its type, or a target to create appeared.
        """
        self._server.broadcast(self._tr("command.sync.success"))
        started = time.monotonic()
        sync_config = runtime.config.command.action.sync
        self._save_world(sync_config.save_world, runtime.save_world_regex)
        # The backup and the save took a while; a mirror started meanwhile holds newer data than the backup.
        if runtime.backup is not None and sync_config.ensure_server_closed:
            try:
                self._ensure_stopped(runtime)
            except BackupUnavailable as e:
                raise self._refuse("stale", e) from e
        try:
            stats = runtime.world_sync.sync(
                plan, lambda path: self._server.logger.warning(self._tr("command.sync.retained_kept", title=False, path=path)),
            )
        except SourceVanished as e:
            refusal = self._announce("command.sync.fail.vanished")
            self._server.logger.warning(self._tr("command.sync.fail.vanished_path", title=False, path=e.path))
            raise refusal from e
        except TargetAppeared as e:
            refusal = self._announce("command.sync.fail.target_appeared")
            self._server.logger.warning(self._tr("command.sync.fail.target_appeared_path", title=False, path=e.path))
            raise refusal from e
        except PathsClash as e:
            raise self._refuse_clash(e.pairs) from e
        duration = format_duration(time.monotonic() - started)
        stats = replace(stats, skipped=len(plan.skipped))

        if stats.changed:
            self._server.broadcast(self._tr("command.sync.completed", time=duration, stats=stats_text(self._tr, stats) or ""))
        else:
            self._server.broadcast(self._tr("command.sync.identical"))
        return SyncRecord(
            started_at,
            operator,
            SyncStatus.SUCCESS if stats.changed else SyncStatus.IDENTICAL,
            duration=duration,
            stats=stats,
            backup_id=backup_id,
        )

    def _save_world(self, config: SaveWorldConfig, saved_pattern: Pattern[str]) -> None:
        """Save the source world and wait, up to the configured time, for the server to report it saved."""
        if config.turn_off_auto_save:
            self._server.execute(config.commands.auto_save_off)
        try:
            with self._save_waiter.watch(saved_pattern) as saved:
                self._server.execute(config.commands.save_all_worlds)
                saved.wait(config.save_world_max_wait_sec)
        finally:
            if config.turn_off_auto_save:
                self._server.execute(config.commands.auto_save_on)
