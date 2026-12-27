import json
import os
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Iterator, Optional

import requests
from mcdreforged.api.all import CommandContext, CommandSource, Info, Literal, PlayerCommandSource, PluginServerInterface, RAction, RColor, RText, RTextBase, RTextList, SimpleCommandBuilder, new_thread, Integer, GreedyText

from mirror_mcsmcdr.constants import PLUGIN_ID, TITLE
from mirror_mcsmcdr.config import ConfigFileError, MultiConfigLoader, MirrorConfig
from mirror_mcsmcdr.mcdr_config import MCDRConfigError
from mirror_mcsmcdr.runtime import MirrorRuntime, advanced_console_config, sync_source, sync_targets
from mirror_mcsmcdr.sync.workflow import SyncWorkflow, backup_error_console_lines, describe_backup_error
from mirror_mcsmcdr.sync.backup import BackupError, BackupUnavailable, BackupWarning, MirrorBackup, ResolvedBackup
from mirror_mcsmcdr.text_utils import detail_lines, help_msg, rejection_lines, render, report_close_errors, rtr, stats_text, status_key
from mirror_mcsmcdr.server import REQUEST_ERRORS, Action, MCSManagerProxyError, Origin, ProcessIdentity, ProcessInfo, ProcessTracker, RecoverOutcome, RecoverResult, Reviewed, ScreenError, ScreenMissing, ServerState, StatusSnapshot, WaitEnd, WaitResult
from mirror_mcsmcdr.sync.history import SyncRecord, SyncStatus
from mirror_mcsmcdr.command_utils.page_utils import Page
from mirror_mcsmcdr.command_utils.confirmation_utils import ConfirmationTask, ConfirmationManager

PAGE_SIZE = 5
CONSOLE_OPERATOR = "[console]"
_CONFIRM_PROMPTS = frozenset({"start", "stop", "kill", "forcekill", "sync", "recover"})
_CHECK_ERRORS: tuple[type[Exception], ...] = (*REQUEST_ERRORS, ScreenError)
# Panel status codes with a message of their own under mcsm.error; others use mcsm.error.other.
_MCSM_STATUS_KEYS = frozenset({400, 403, 500, 503})

CommandAction = Callable[[MirrorRuntime], object]


def _check_detail(error: Exception) -> str:
    if isinstance(error, requests.RequestException):
        return f"{type(error).__name__}: {error}"
    return str(error)


def operator_name(source: CommandSource) -> str:
    """The name a source confirms and syncs under: the player name, or "[console]" for any other source."""
    return source.player if isinstance(source, PlayerCommandSource) else CONSOLE_OPERATOR


def resolve_backup(runtime: MirrorRuntime, backup: MirrorBackup, working_directory: str) -> ResolvedBackup:
    """
    Resolve the backup of what a sync with ``runtime`` would overwrite now, as its sync plan says.

    Used to report on the backup before a sync.

    :param working_directory: The working directory of the MCDR running this plugin; the default sync source.
    :raises BackupError: The backup cannot be resolved, including when the sync targets cannot be read.
    """
    try:
        targets = sync_targets(runtime.config)
    except MCDRConfigError as e:
        raise BackupUnavailable.from_mcdr_config(e) from e
    plan = runtime.world_sync.plan(sync_source(runtime.config, working_directory), targets)
    return backup.resolve(plan.existing_targets, plan.selection.paths)


class MultiMirrorManager:
    """Owns the plugin config and one :class:`MirrorManager` per command prefix."""

    def __init__(self, server: PluginServerInterface) -> None:
        self.server = server
        self.loader = MultiConfigLoader(server)
        self.managers: dict[str, MirrorManager] = {}
        try:
            self.loader.load()
        except ConfigFileError as e:
            self._log_config_error(e)
            server.broadcast(rtr("multi_manager.init.config_invalid", plugin_id=PLUGIN_ID))
            return

        failed: list[str] = []
        for command_prefix in self.loader.get_all_prefix():
            try:
                manager = MirrorManager(
                    server,
                    self.loader.get_mirror_config(command_prefix),
                    command_prefix,
                    reload_method=self.reload_config,
                )
                server.register_event_listener("mcdr.general_info", manager.on_info)
                server.register_event_listener("mcdr.user_info", manager.on_user_info)
                self.managers[command_prefix] = manager
            except Exception as e:
                server.logger.error(rtr("multi_manager.init.error", prefix=command_prefix, e=e))
                server.logger.error(e, exc_info=e)
                failed.append(command_prefix)

        success_info = rtr("multi_manager.init.success", prefix=", ".join(self.managers))
        fail_info = (rtr("multi_manager.init.fail",title=False,prefix=" §7/§c " + " ".join(failed)) if failed else "")
        server.broadcast(RTextList(success_info, " ", fail_info))

    def reload_config(self, prefix: str) -> bool:
        """
        Reload the plugin config and apply its section for ``prefix``.

        A prefix that is gone from the config disables its manager.

        :return: Whether the new config was applied.
        """
        manager = self.managers[prefix]
        try:
            self.loader.load()
            config = self.loader.get_mirror_config(prefix) if prefix in self.loader.get_all_prefix() else None
        except ConfigFileError as e:
            self._log_config_error(e)
            self.server.broadcast(manager.rtr("manager.reload.fail"))
            return False
        except Exception as e:
            self.server.logger.error(e, exc_info=e)
            self.server.broadcast(manager.rtr("manager.reload.fail"))
            return False
        if config is None:
            self.server.broadcast(rtr("multi_manager.init.prefix_notfound", prefix=prefix))
            manager.disable()
            return False
        return manager.reload_config(config)

    def _log_config_error(self, error: ConfigFileError) -> None:
        # The path is for the console only.
        self.server.logger.error(rtr("config_loader.invalid", title=False, path=error.path, error=error.detail))

    def on_unload(self) -> None:
        for manager in self.managers.values():
            manager.on_unload()


class MirrorManager:
    """Controls one mirror server through the commands registered under its prefix."""

    def __init__(
        self,
        server: PluginServerInterface,
        config: MirrorConfig,
        command_prefix: str,
        reload_method: Callable[[str], bool],
    ) -> None:
        self.server = server
        self.command_prefix = command_prefix
        self.server_name = config.display.server_name
        self._server_type = "mcdr" if config.is_mcdr else "server"
        # Outlives the runtimes so tracking survives config reloads.
        self._tracker = ProcessTracker(
            Path(server.get_data_folder()) / command_prefix / "process.json",
            lambda key, **kwargs: server.logger.warning(self.rtr(f"process_record.{key}", title=False, **kwargs)),
        )
        self.confirmations = ConfirmationManager(self._on_confirmation_timeout)
        self._sync_workflow = SyncWorkflow(server, self.rtr)
        # Kept while disabled for unload cleanup; replaced only under the sync workflow hold.
        self._runtime: Optional[MirrorRuntime] = None
        self._available = False
        # Ticket of the latest awaited start/stop/kill; waits on older tickets stop reporting.
        self._latest_action = 0
        # Spans running an action and taking its ticket, so tickets follow execution order.
        self._action_lock = Lock()
        self._unloaded = False
        # Excludes adopting and launching from unload, so neither the record is written nor the mirror started after it.
        # Taken before the controller's action lock.
        self._lifecycle_lock = Lock()

        server.logger.info(rtr("manager.load", prefix=command_prefix))
        self._register_commands(reload_method)
        runtime = self._apply_config(config)
        if runtime is not None:
            self._recover_on_load(runtime)

    def _register_commands(self, reload_method: Callable[[str], bool]) -> None:
        command_prefix = self.command_prefix
        builder = SimpleCommandBuilder()
        builder.command(f"{command_prefix}", self.help)
        builder.command(f"{command_prefix} reload", lambda source, context: reload_method(command_prefix))
        builder.command(f"{command_prefix} help", self.help)
        builder.command(f"{command_prefix} status", self.status)
        builder.command(f"{command_prefix} start", self.start)
        builder.command(f"{command_prefix} stop", self.stop)
        builder.literal("-r", lambda _: Literal(("-r", "--retry")))
        builder.command(f"{command_prefix} stop -r", lambda source, context: self.stop(source, context, retry=True))
        builder.command(f"{command_prefix} kill", self.kill)
        builder.literal("-f", lambda _: Literal(("-f", "--force")))
        builder.command(f"{command_prefix} kill -f", lambda source, context: self.kill(source, context, force=True))
        builder.command(f"{command_prefix} sync", self.sync)
        builder.arg("pid", Integer)
        builder.command(f"{command_prefix} recover", self.recover)
        builder.command(f"{command_prefix} recover <pid>", self.recover)
        builder.literal("-a", lambda _: Literal(("-a", "--full")))
        builder.command(f"{command_prefix} recover -a", lambda source, context: self.recover(source, context, full=True))
        builder.command(f"{command_prefix} recover -a <pid>", lambda source, context: self.recover(source, context, full=True))
        builder.arg("page", Integer)
        builder.command(f"{command_prefix} history", self.history)
        builder.command(f"{command_prefix} history <page>", self.history)
        builder.command(f"{command_prefix} confirm", self.confirm)
        builder.arg("count", Integer)
        builder.arg("cmd", GreedyText)
        builder.command(f"{command_prefix} log", self.log_help)
        builder.command(f"{command_prefix} log <count>", self.set_console_log_limit)
        builder.command(f"{command_prefix} log enable", lambda source, context: self.set_console_log(source, context, True))
        builder.command(f"{command_prefix} log disable", lambda source, context: self.set_console_log(source, context, False))
        builder.command(f"{command_prefix} input <cmd>", self.mirror_input)
        builder.register(self.server)

    def rtr(self, key: str, title: bool = True, **kwargs: Any) -> RTextBase:
        """Translate ``key`` with this manager's prefix, server name and server type filled in."""
        server_type = rtr(f"command.recover.server_type.{self._server_type}", title=False)
        return rtr(key, title, prefix=self.command_prefix, server_name=self.server_name, server_type=server_type, **kwargs)

    def _apply_config(self, config: MirrorConfig) -> Optional[MirrorRuntime]:
        """
        Build a runtime from ``config`` and make it current.

        :return: The new runtime, or None on failure with the previous state left untouched.
        """
        try:
            data_path = Path(self.server.get_data_folder()) / self.command_prefix
            runtime = MirrorRuntime.build(config, data_path, self._tracker)
        except Exception as e:
            if self.server.is_server_startup():
                self.server.say(self.rtr("manager.reload.fail"))
            self.server.logger.error(e, exc_info=e)
            return None
        self.server_name = config.display.server_name
        self._server_type = "mcdr" if config.is_mcdr else "server"
        self._runtime = runtime
        self._available = True
        for error in runtime.proxy_errors:
            if error.reason is not None:
                self.server.broadcast(self.rtr(f"manager.reload.fail.{error.reason}", proxy=error.proxy))
            else:
                self.server.broadcast(self.rtr("manager.reload.fail.proxy", proxy=error.proxy, keys="', '".join(error.missing_keys)))
            if error.reason == "screen_missing":
                # PATH names directories: console only.
                self.server.logger.warning(rtr("screen.missing_detail", title=False, path=os.environ.get("PATH", "")))
        if runtime.subprocess_terminal is not None:
            advanced_console = advanced_console_config(config)
            if advanced_console is not None:
                self.server.broadcast(self.rtr("manager.reload.advanced_console"))
                self.server.logger.warning(self.rtr("manager.reload.advanced_console_path", title=False, path=advanced_console))
        if config.mcsm.enable and config.terminal.enable:
            self.server.logger.info(self.rtr("manager.reload.terminal_unused", title=False))
        if runtime.backup is not None:
            self._diagnose_backup(runtime, runtime.backup)
        return runtime

    @new_thread(f"{TITLE}-backup")
    def _diagnose_backup(self, runtime: MirrorRuntime, backup: MirrorBackup) -> None:
        """
        Tell the console early what a sync would run into. This decides nothing; each sync checks again.

        Runs in the background because running the mirror's PrimeBackup may take long, and a reload must not wait for it.
        Reports nothing once ``runtime`` is no longer current, or after unload.
        """
        def current() -> bool:
            return not self._unloaded and self._runtime is runtime

        try:
            resolved = resolve_backup(runtime, backup, self.server.get_mcdr_config()["working_directory"])
            backup.probe(resolved)
            warnings = backup.warnings(resolved)
        except BackupError as e:
            if current():
                self.server.logger.warning(self.rtr("manager.backup.unavailable", title=False, reason=describe_backup_error(self.rtr, e)))
                for line in backup_error_console_lines(self.rtr, e):
                    self.server.logger.warning(line)
            return
        except Exception as e:
            if current():
                self.server.logger.warning(self.rtr("manager.backup.unavailable", title=False, reason=str(e)), exc_info=e)
            return
        if current():
            self.server.logger.info(self.rtr("manager.backup.ready", title=False, version=resolved.plugin_version, path=resolved.plugin_path))
            self._log_backup_warnings(warnings)

    def _log_backup_warnings(self, warnings: list[BackupWarning]) -> None:
        # The warnings name paths: console only.
        for warning in warnings:
            self.server.logger.warning(self.rtr(f"command.sync.backup.warning.{warning.key}", title=False, **warning.kwargs))

    def reload_config(self, config: MirrorConfig) -> bool:
        """
        Apply ``config`` unless a sync, start or stop is in progress.

        :return: Whether it was applied.
        """
        with self._sync_workflow.hold() as held:
            if not held:
                self.server.broadcast(self.rtr("manager.reload.fail.syncing"))
                return False
            previous = self._runtime
            # A new runtime would not know it has to wait for this start or stop.
            try:
                settling = previous.controller.settling() if previous is not None else None
            except _CHECK_ERRORS as error:
                # An unreachable backend must not block reloading the config that would fix it.
                self.server.logger.warning(self.rtr("manager.reload.check_failed", title=False, e=_check_detail(error)))
                settling = None
            if settling is not None:
                self.server.broadcast(self.rtr(f"manager.reload.fail.{settling.value}"))
                return False
            if self._apply_config(config) is None:
                return False
            # The new runtime's proxy cannot reach the process the previous one started.
            if previous is not None and previous.subprocess_terminal is not None:
                previous.subprocess_terminal.forcekill()
            self.server.broadcast(self.rtr("manager.reload.success"))
            return True

    def disable(self) -> None:
        """Refuse commands until the next successful reload. The runtime is kept for cleanup on unload."""
        self._available = False

    def _active_runtime(self) -> Optional[MirrorRuntime]:
        return self._runtime if self._available else None

    def help(self, source: CommandSource, _: CommandContext) -> None:
        source.reply(help_msg(self.server_name, self.command_prefix))
        if self._runtime is not None:
            source.reply(self._proxy_info(self._runtime))

    @staticmethod
    def _proxy_info(runtime: MirrorRuntime) -> RTextList:
        config = runtime.config
        misconfigured = {error.proxy for error in runtime.proxy_errors}
        info = RTextList(rtr("command.proxy.title", False))
        for name, proxy_config in (("mcsm", config.mcsm), ("terminal", config.terminal)):
            if name in misconfigured:
                text = RText(name, RColor.red).h(rtr("command.proxy.error", False))
            elif name == "terminal" and proxy_config.enable and config.mcsm.enable:
                text = RText(name, RColor.gray).h(rtr("command.proxy.unused", False))
            elif proxy_config.enable:
                text = RText(name, RColor.green).h(rtr("command.proxy.enabled", False))
            else:
                text = RText(name, RColor.gray).h(rtr("command.proxy.disabled", False))
            info.append(" | ", text)
        return info

    def _check_permission(self, runtime: MirrorRuntime, source: CommandSource, command: str) -> bool:
        """Whether ``source`` may run ``command``; if not, tell it why."""
        required_permission = runtime.config.command.permission.requirement_of(command)
        if required_permission == "console":
            if source.is_console:
                return True
            source.reply(self.rtr("manager.console_only"))
            return False
        if source.has_permission(required_permission):
            return True
        source.reply(self.rtr("manager.permission_denied"))
        return False

    def _run_command(
        self,
        command: str,
        source: CommandSource,
        action: CommandAction,
        confirmable: bool = True,
        confirm_if: Optional[Callable[[MirrorRuntime], Optional[bool]]] = None,
        checked: Optional[Action] = None,
        retry: bool = False,
    ) -> None:
        """
        Run ``action`` if the manager is available and the source is permitted.

        A confirmable command whose config requires confirmation is parked instead.
        Once confirmed, it goes through the availability and permission checks again.

        :param confirm_if: Called once before a confirmable command is run or parked.
            It returns whether the command must be confirmed regardless of the config.
            None drops the command; ``confirm_if`` reports why.
        :param checked: The server action that ``action`` carries out. It is checked against the status
            before ``confirm_if`` and before parking, so nobody confirms what would be refused.
            It also picks the confirmation prompt.
        :param retry: Whether ``checked`` is a repeated stop, checked as such.
        """
        runtime = self._active_runtime()
        if runtime is None:
            source.reply(self.rtr("manager.unavailable"))
            return

        operator = operator_name(source)
        if confirmable:
            previous = self.confirmations.cancel(operator)
            if previous is not None:
                source.reply(self.rtr("command.confirm.previous", action=previous.action))

        if not self._check_permission(runtime, source, command):
            return
        if not confirmable:
            action(runtime)
            return

        action_config = runtime.config.command.action
        # input and log have no action config.
        must_confirm = action_config.requires_confirm(command)
        if checked is not None and (must_confirm or confirm_if is not None):
            if not self._precheck(runtime, source, command, checked, retry):
                return
        if confirm_if is not None:
            forced = confirm_if(runtime)
            if forced is None:
                return
            must_confirm = must_confirm or forced
        if must_confirm:
            self.confirmations.request(
                operator,
                command,
                source,
                lambda: self._run_command(command, source, action, confirmable=False),
                action_config.confirm.timeout,
            )
            what = checked.value if checked is not None else command
            key = f"command.confirm.prompts.{what}" if what in _CONFIRM_PROMPTS else "command.confirm.prompt"
            source.reply(self.rtr(key).set_click_event(RAction.run_command, f"{self.command_prefix} confirm"))
            return
        action(runtime)

    def _precheck(self, runtime: MirrorRuntime, source: CommandSource, command: str, action: Action, retry: bool) -> bool:
        """Whether the status allows ``action`` now. If not, tell ``source`` why, as the run itself would."""
        with self._report_api_error(source):
            result = runtime.controller.check(action, retry)
            if result.accepted:
                return True
            for line in rejection_lines(self.rtr, command, result):
                source.reply(line)
        return False

    @contextmanager
    def _report_api_error(self, source: CommandSource, superseded: Callable[[], bool] = lambda: False) -> Iterator[None]:
        """Reply MCSM request and screen errors to ``source`` and swallow them; other exceptions propagate."""
        try:
            yield
        except _CHECK_ERRORS as e:
            if superseded():
                return
            if not isinstance(e, (MCSManagerProxyError, ScreenError)):
                self.server.logger.warning(rtr("mcsm.error.request_detail", title=False, e=_check_detail(e)))
            self._tell_error(source, e)
        except Exception:
            source.reply(rtr("error.unknown"))
            raise

    def _tell_error(self, source: CommandSource, error: Exception) -> None:
        """Reply an MCSM, screen or request error to ``source`` without exposing console details."""
        if isinstance(error, MCSManagerProxyError):
            self.server.logger.warning(rtr("mcsm.error.detail", title=False, code=error.status_code, detail=error.detail))
            known = error.status_code in _MCSM_STATUS_KEYS
            reason = rtr(f"mcsm.error.{error.status_code if known else 'other'}", title=False, code=error.status_code)
            source.reply(rtr("mcsm.error.request", e=reason))
        elif isinstance(error, ScreenError):
            # Names the screen session, pid and arguments: console only.
            self.server.logger.warning(rtr("screen.error_detail", title=False, e=error))
            if isinstance(error, ScreenMissing):
                self.server.logger.warning(rtr("screen.missing_detail", title=False, path=os.environ.get("PATH", "")))
            source.reply(rtr("screen.missing" if isinstance(error, ScreenMissing) else "screen.error"))
        elif isinstance(error, (requests.ConnectionError, requests.Timeout)):
            source.reply(rtr("mcsm.error.unreachable"))
        else:
            source.reply(rtr("mcsm.error.request", e=type(error).__name__))

    def _execute(
        self, runtime: MirrorRuntime, source: CommandSource, action: Action, listed: Optional[frozenset[ProcessIdentity]] = None, retry: bool = False,
    ) -> bool:
        """
        Carry out ``action`` and announce it, or tell ``source`` why it was refused.

        :return: Whether the action was accepted.
        """
        command = "kill" if action is Action.FORCEKILL else action.value
        with self._report_api_error(source):
            if action is Action.START:
                with self._lifecycle_lock:
                    if self._unloaded:
                        return False
                    result = runtime.controller.execute(action, listed, retry)
            else:
                result = runtime.controller.execute(action, listed, retry)
            if result.accepted:
                self.server.broadcast(self.rtr("command._execute.success", prompt=self.rtr(f"command.{command}.success", title=False)))
                return True
            for line in rejection_lines(self.rtr, command, result):
                source.reply(line)
        return False

    def status(self, source: CommandSource, context: CommandContext) -> None:
        self._run_command("status", source, lambda runtime: self._status(runtime, source))

    def _status(self, runtime: MirrorRuntime, source: CommandSource) -> None:
        with self._report_api_error(source):
            snapshot = runtime.controller.status(scan=True)
            if snapshot.evidence.empty:
                prompt = self.rtr("command.status.unsupported", title=False)
                self.server.broadcast(self.rtr("command._execute.fail", prompt=prompt))
                return
            prompt = self.rtr(f"command.state.{snapshot.state.value}", title=False)
            if snapshot.anomalies:
                prompt = RTextList(prompt, " §7/ ", self.rtr(status_key(snapshot), title=False))
            self.server.broadcast(self.rtr("command._execute.success", prompt=prompt))
            self._report_status_details(runtime, source, snapshot)

    def _report_status_details(self, runtime: MirrorRuntime, source: CommandSource, snapshot: StatusSnapshot) -> None:
        """Tell ``source`` alone what the status is made of."""
        evidence = snapshot.evidence
        protected: set[str] = set(runtime.config.display.protected_process_info)
        if evidence.port is not None:
            # The console gets every process, unfiltered.
            for info in (evidence.mcdr_process, *(evidence.child_processes or (evidence.server_process,))):
                if info is not None:
                    self.server.logger.info(self._console_process_line(info))
            if evidence.mcdr_alive is not None:
                source.reply(self.rtr("command.status.mcdr", title=False, process=self._single_process_text(evidence.mcdr_process, protected)))
            if evidence.child_processes:
                # Until the server process is identified, every child counts as the server.
                source.reply(self.rtr("command.status.children", title=False, processes=self._processes_text(evidence.child_processes, protected)))
            else:
                source.reply(self.rtr("command.status.server", title=False, process=self._single_process_text(evidence.server_process, protected)))
            if evidence.others_count:
                source.reply(self.rtr("command.status.others", title=False, count=evidence.others_count))
            if evidence.foreign_listeners:
                self._report_processes(runtime, source, evidence.foreign_listeners, "command.status.foreign", title=False, port=evidence.port)
            else:
                port_state = "listening" if evidence.port_listening else "closed"
                source.reply(self.rtr(f"command.status.port.{port_state}", title=False, port=evidence.port))
            if evidence.untracked:
                self._report_processes(runtime, source, evidence.untracked, "command.status.untracked", title=False)
        for line in detail_lines(self.rtr, snapshot):
            source.reply(line)

    def _report_processes(
        self, runtime: MirrorRuntime, source: CommandSource, processes: tuple[ProcessInfo, ...], key: str, title: bool = True, **kwargs: Any,
    ) -> None:
        """
        Tell ``source`` about processes under the translation key ``key``, leaving out what the config protects.

        The console always gets their names, pids and command lines.

        :param title: Whether the first line starts a message of its own instead of continuing one.
        :param kwargs: Translation arguments for the first line.
        """
        for info in processes:
            self.server.logger.info(self._console_process_line(info))
        protected: set[str] = set(runtime.config.display.protected_process_info)
        foreign = sum(info.origin is Origin.UNTRACKED for info in processes)
        if {"name", "pid"} <= protected:
            source.reply(self.rtr(f"{key}.count", title, count=len(processes), foreign=foreign, **kwargs))
            return
        source.reply(self.rtr(f"{key}.title", title, count=len(processes), **kwargs))
        for info in processes:
            source.reply(self.rtr(f"command.process.item.{info.origin.value}", title=False, process=self._process_text(info, protected)))

    def _console_process_line(self, info: ProcessInfo) -> RTextBase:
        """Everything about a process, including its command line; for the console only."""
        return self.rtr(
            "command.process.console",
            title=False,
            name=info.name or "?",
            pid=info.pid if info.pid is not None else "?",
            cmdline=info.cmdline,
            origin=self.rtr(f"command.process.origin.{info.origin.value}", title=False),
        )

    # Process texts are kept as translations, so each recipient reads them in its own language.
    def _single_process_text(self, info: Optional[ProcessInfo], protected: set[str]) -> RTextBase:
        if info is None:
            return self.rtr("command.status.not_running", title=False)
        if {"name", "pid"} <= protected:
            return self.rtr("command.status.running", title=False)
        return self._process_text(info, protected)

    def _processes_text(self, infos: tuple[ProcessInfo, ...], protected: set[str]) -> RTextBase:
        if {"name", "pid"} <= protected:
            return self.rtr("command.status.count", title=False, count=len(infos))
        return RTextBase.join(self.rtr("command.process.separator", title=False), (self._process_text(info, protected) for info in infos))

    def _process_text(self, info: ProcessInfo, protected: set[str]) -> RTextBase:
        if info.pid is None:
            return self.rtr("command.process.unreadable", title=False)
        if "pid" in protected:
            return RText(info.name or "?")
        if "name" in protected:
            return self.rtr("command.process.text.pid", title=False, pid=info.pid)
        return self.rtr("command.process.text.full", title=False, name=info.name or "?", pid=info.pid)

    def start(self, source: CommandSource, context: CommandContext) -> None:
        self._run_command("start", source, lambda runtime: self._manual_start(runtime, source), checked=Action.START)

    @contextmanager
    def _held_runtime(
        self, checked: MirrorRuntime, source: CommandSource, command: str, busy_reply: Callable[[], RTextBase],
    ) -> Iterator[Optional[MirrorRuntime]]:
        """Resolve the runtime under the hold so a reload cannot replace it during the command."""
        with self._sync_workflow.hold() as held:
            if not held:
                source.reply(busy_reply())
                yield None
                return
            runtime = self._active_runtime()
            if runtime is None:
                source.reply(self.rtr("manager.unavailable"))
            elif runtime is not checked and not self._check_permission(runtime, source, command):
                runtime = None
            yield runtime

    def _manual_start(self, checked: MirrorRuntime, source: CommandSource) -> None:
        def busy_reply() -> RTextBase:
            return self.rtr("command._execute.fail", prompt=self.rtr("command.start.fail.syncing", title=False))

        with self._held_runtime(checked, source, "start", busy_reply) as runtime:
            if runtime is not None:
                self._start(runtime, source)

    def _start(self, runtime: MirrorRuntime, source: CommandSource) -> bool:
        """
        Start the mirror, then announce in the background whether it came up.

        :return: Whether the start was accepted.
        """
        ticket = self._execute_awaited(runtime, source, Action.START)
        if ticket is None:
            return False
        self._await_ready(runtime, source, ticket)
        return True

    def _execute_awaited(
        self, runtime: MirrorRuntime, source: CommandSource, action: Action, listed: Optional[frozenset[ProcessIdentity]] = None, retry: bool = False,
    ) -> Optional[int]:
        """
        Carry out ``action`` and make it the action whose outcome is reported.

        :return: The ticket of the action; None if it was not accepted.
        """
        with self._action_lock:
            if not self._execute(runtime, source, action, listed, retry):
                return None
            self._latest_action += 1
            return self._latest_action

    @new_thread(f"{TITLE}-start")
    def _await_ready(self, runtime: MirrorRuntime, source: CommandSource, ticket: int) -> None:
        def failed(snapshot: StatusSnapshot) -> bool:
            # A panel may still report stopped right after the start request, and unknown while busy.
            if snapshot.evidence.panel_state is not None:
                return False
            return snapshot.state in (ServerState.STOPPED, ServerState.UNKNOWN) or bool(snapshot.anomalies)

        timeout = runtime.config.command.action.start.timeout
        self._await_state(runtime, source, ticket, ServerState.RUNNING, timeout, failed, "command.start.ready", "command.start.not_ready")

    @new_thread(f"{TITLE}-stop")
    def _await_stopped(self, runtime: MirrorRuntime, source: CommandSource, ticket: int, action: Action) -> None:
        def failed(snapshot: StatusSnapshot) -> bool:
            # A foreign listener will not go away by waiting. A panel reports unknown only while busy.
            # A kill passes through odd states (MCDR exiting before its server), so only the timeout fails it.
            return action is Action.STOP and snapshot.state is ServerState.UNKNOWN and snapshot.evidence.panel_state is None

        timeout = runtime.config.command.action.stop.timeout
        missed = self._await_state(runtime, source, ticket, ServerState.STOPPED, timeout, failed, "command.stop.stopped", "command.stop.not_stopped")
        if action is not Action.STOP or missed is None or missed.end is not WaitEnd.TIMEOUT:
            return
        if missed.snapshot.is_exactly(ServerState.RUNNING) or missed.snapshot.is_exactly(ServerState.MCDR_ONLY):
            source.reply(self.rtr("command.stop.hint.timeout", title=False))
        elif missed.snapshot.is_exactly(ServerState.STOPPING) and missed.snapshot.evidence.panel_state is not None:
            # The panel is still stopping; only a kill cuts it short.
            source.reply(self.rtr("command.stop.hint.kill", title=False))

    def _await_state(
        self, runtime: MirrorRuntime, source: CommandSource, ticket: int, state: ServerState, timeout: float,
        failed: Callable[[StatusSnapshot], bool], reached_key: str, missed_key: str,
    ) -> Optional[WaitResult]:
        """
        Tell everyone whether the action with ``ticket`` brought the mirror to ``state``.

        Only the sender gets the details of a miss. Nothing is reported if a newer action, the unload,
        or a reload or disable that retired ``runtime`` came first.

        Only transient check errors allow the wait to continue.
        The console gets the first such error, and the sender gets the one still present at the timeout.

        :param failed: Whether a status will not change by waiting longer.
        :return: The wait result if it missed ``state`` and the miss was reported; None otherwise.
        """
        def superseded() -> bool:
            return self._unloaded or self._latest_action != ticket or self._active_runtime() is not runtime

        first_errors: list[Exception] = []

        def tolerate(error: Exception) -> bool:
            if isinstance(error, MCSManagerProxyError):
                transient = error.status_code == 429 or 500 <= error.status_code < 600
            elif isinstance(error, ScreenError):
                transient = not isinstance(error, ScreenMissing)
            else:
                transient = isinstance(error, (requests.ConnectionError, requests.Timeout, json.JSONDecodeError))
            if not transient:
                return False
            if not first_errors:
                first_errors.append(error)
                self.server.logger.warning(self.rtr("error.check_failed", title=False, e=_check_detail(error)))
            return True

        with self._report_api_error(source, superseded):
            waited = runtime.controller.wait_until(
                lambda snapshot: snapshot.is_exactly(state),
                timeout=timeout,
                interval=runtime.config.command.action.check_status_interval,
                give_up=failed,
                cancelled=superseded,
                tolerate=tolerate,
            )
            # A newer action owns the terminal now (a start closes it itself); a retired runtime must not touch it.
            if waited.end is WaitEnd.REACHED and state is ServerState.STOPPED and not superseded():
                report_close_errors(self.server, self.rtr, runtime.controller.close_terminal())
                # A mirror outside the record shows only in a scan, too slow for every check.
                try:
                    scanned = runtime.controller.status(scan=True)
                except _CHECK_ERRORS as error:
                    # The wait already saw it stopped; the scan is only a second look.
                    self.server.logger.warning(self.rtr("command.recover.auto.error", title=False, e=_check_detail(error)))
                    scanned = waited.snapshot
                if not scanned.is_exactly(state):
                    waited = WaitResult(WaitEnd.GAVE_UP, scanned)
            if superseded():
                return None
            if waited.end is WaitEnd.REACHED:
                prompt = self.rtr(reached_key, title=False)
                self.server.broadcast(self.rtr("command._execute.success", prompt=prompt))
                return None
            status = self.rtr(status_key(waited.snapshot), title=False)
            self.server.broadcast(self.rtr(missed_key, status=status))
            if waited.error is not None:
                if waited.error is not first_errors[0]:
                    self.server.logger.warning(self.rtr("error.check_failed_final", title=False, e=_check_detail(waited.error)))
                self._tell_error(source, waited.error)
            for line in detail_lines(self.rtr, waited.snapshot):
                source.reply(line)
            return waited
        return None

    def recover(self, source: CommandSource, context: CommandContext, full: bool = False) -> None:
        pid: Optional[int] = context.get("pid")
        # Filled by the review: adopt what was shown then, even if confirmed later.
        shown: list[Reviewed] = []
        self._run_command(
            "recover",
            source,
            lambda runtime: self._recover(runtime, source, pid, shown[0] if shown else None, full),
            confirm_if=lambda runtime: self._recover_needs_confirm(runtime, source, pid, shown, full),
        )

    def _recover_needs_confirm(self, runtime: MirrorRuntime, source: CommandSource, pid: Optional[int], shown: list[Reviewed], full: bool) -> Optional[bool]:
        """
        Whether adopting must be confirmed. What would be adopted is shown and must be confirmed,
        unless only an MCDR named by its pid would be.

        :param shown: Receives what would be adopted.
        :return: None if nothing would be adopted, after telling the source why.
        """
        with self._report_api_error(source):
            result = runtime.controller.recover(pid, dry_run=True, full=full)
            if not result.ok:
                self._report_recover_failure(runtime, source, result, pid)
                return None
            assert result.picked is not None and result.reviewed is not None
            shown.append(result.reviewed)
            if full:
                self._report_processes(runtime, source, result.terminal, "command.recover.terminal", title=False)
                return True
            if pid is not None:
                return False
            self._report_processes(runtime, source, (result.picked,), "command.recover.found", title=False)
            return True
        return None

    @new_thread(f"{TITLE}-recover")
    def _recover(self, checked: MirrorRuntime, source: CommandSource, pid: Optional[int], shown: Optional[Reviewed], full: bool) -> None:
        def busy_reply() -> RTextBase:
            return self.rtr("command._execute.fail", prompt=self.rtr("command.recover.fail.syncing", title=False))

        # A sync must not see the mirror change hands between its stop and restart.
        with self._held_runtime(checked, source, "recover", busy_reply) as runtime:
            if runtime is None:
                return
            with self._report_api_error(source):
                with self._lifecycle_lock:
                    if self._unloaded:
                        return
                    result = runtime.controller.recover(pid, shown=shown, full=full)
                if not result.ok:
                    self._report_recover_failure(runtime, source, result, pid)
                    return
                assert result.picked is not None
                prompt = self.rtr("command.recover.success", title=False)
                self.server.broadcast(self.rtr("command._execute.success", prompt=prompt))
                self._report_processes(runtime, source, result.terminal or (result.picked,), "command.recover.adopted", title=False)
                if not result.console:
                    source.reply(self.rtr("command.recover.no_console", title=False))
                if result.observe_error is not None:
                    self.server.logger.warning(self.rtr("command.recover.observe_failed", title=False, e=result.observe_error))

    def _report_recover_failure(self, runtime: MirrorRuntime, source: CommandSource, result: RecoverResult, pid: Optional[int]) -> None:
        """Tell ``source`` why nothing was adopted, listing the candidates if there were any."""
        prompt = self.rtr(f"command.recover.fail.{result.outcome.value}", title=False, pid=pid)
        source.reply(self.rtr("command._execute.fail", prompt=prompt))
        if result.outcome in (RecoverOutcome.AMBIGUOUS, RecoverOutcome.NOT_FOUND) and result.found:
            self._report_processes(runtime, source, result.found, "command.recover.found", title=False)

    @new_thread(f"{TITLE}-recover")
    def _recover_on_load(self, runtime: MirrorRuntime) -> None:
        """
        Look for the mirror's MCDR running outside the record, such as one started by hand or by an older plugin version.

        Adopt it if the config allows and nothing makes it doubtful; otherwise only report it.
        A plain server is never adopted here: a Java process in the launch path is weaker evidence than an MCDR.
        """
        plain = not runtime.config.is_mcdr
        auto = runtime.config.terminal.auto_recover and not plain
        # So a reload cannot swap the runtime during the adoption.
        with self._sync_workflow.hold() as held:
            # A reload, start or sync took the hold first; it or a manual recover handles the process.
            if not held:
                return
            with self._lifecycle_lock:
                if self._unloaded or self._active_runtime() is not runtime:
                    return
                try:
                    result = runtime.controller.recover(None, dry_run=not auto)
                except Exception as e:
                    self.server.logger.warning(self.rtr("command.recover.auto.error", title=False, e=e), exc_info=e)
                    return
        if self._unloaded or result.outcome in (RecoverOutcome.UNSUPPORTED, RecoverOutcome.TRACKED, RecoverOutcome.NONE_FOUND):
            return
        adopted = auto and result.ok
        reason = "adopted" if adopted else (("plain" if plain else "found") if result.ok else result.outcome.value)
        self.server.logger.warning(self.rtr(f"command.recover.auto.console.{reason}", title=False))
        for info in (result.picked,) if result.picked is not None and result.ok else result.found:
            # A dry run marks the process it would adopt; it is left alone, so show it untracked.
            self.server.logger.warning(self._console_process_line(info if adopted else replace(info, origin=Origin.UNTRACKED)))
        if adopted and not result.console:
            self.server.logger.warning(self.rtr("command.recover.no_console", title=False))
        if result.observe_error is not None:
            self.server.logger.warning(self.rtr("command.recover.observe_failed", title=False, e=result.observe_error))
        self.server.broadcast(self.rtr(f"command.recover.auto.{'adopted' if adopted else 'found'}"))

    def stop(self, source: CommandSource, context: CommandContext, retry: bool = False) -> None:
        self._run_command("stop", source, lambda runtime: self._stop(runtime, source, Action.STOP, retry=retry), checked=Action.STOP, retry=retry)

    def kill(self, source: CommandSource, context: CommandContext, force: bool = False) -> None:
        action = Action.FORCEKILL if force else Action.KILL
        # Filled by the review: kill only the processes listed then, even if confirmed later.
        listed: list[frozenset[ProcessIdentity]] = []
        self._run_command(
            "kill",
            source,
            lambda runtime: self._stop(runtime, source, action, listed[0] if listed else None),
            confirm_if=(lambda runtime: self._review_forcekill(runtime, source, listed)) if force else None,
            checked=action,
        )

    def _stop(
        self, runtime: MirrorRuntime, source: CommandSource, action: Action, listed: Optional[frozenset[ProcessIdentity]] = None, retry: bool = False,
    ) -> None:
        """Stop or kill the mirror, then tell everyone once it has stopped."""
        ticket = self._execute_awaited(runtime, source, action, listed, retry)
        if ticket is not None:
            self._await_stopped(runtime, source, ticket, action)

    def _review_forcekill(self, runtime: MirrorRuntime, source: CommandSource, listed: list[frozenset[ProcessIdentity]]) -> Optional[bool]:
        """
        Tell ``source``, before a forced kill is run or confirmed, which processes it would end.

        :param listed: Receives the identities of those processes.
        :return: False; None if there is nothing it could end, so there is nothing to confirm.
        """
        with self._report_api_error(source):
            targets = runtime.controller.forcekill_targets()
            outcome = "unreadable_listener" if targets.unreadable else None if targets.processes else "no_target"
            if outcome is not None:
                prompt = self.rtr(f"command.outcome.{outcome}", title=False)
                source.reply(self.rtr("command._execute.fail", prompt=prompt))
                return None
            listed.append(targets.identities())
            self._report_processes(runtime, source, tuple(info for info, _ in targets.processes), "command.kill.targets")
            return False
        return None

    def sync(self, source: CommandSource, context: CommandContext) -> None:
        self._run_command(
            "sync",
            source,
            lambda runtime: self._sync(runtime, source),
            confirm_if=lambda runtime: self._review_backup(runtime, source),
        )

    def _review_backup(self, runtime: MirrorRuntime, source: CommandSource) -> Optional[bool]:
        """
        Tell ``source``, before the sync is run or confirmed, what the pre-sync backup would not hold.

        :return: Whether the sync must be confirmed because of that; None if no backup can be made, so there is no sync to confirm.
        """
        backup = runtime.backup
        if backup is None:
            return False
        try:
            warnings = backup.warnings(resolve_backup(runtime, backup, self.server.get_mcdr_config()["working_directory"]))
        except BackupError as e:
            source.reply(self.rtr("command.sync.backup.unavailable", reason=describe_backup_error(self.rtr, e)))
            for line in backup_error_console_lines(self.rtr, e):
                self.server.logger.warning(line)
            return None
        if not warnings:
            return False
        source.reply(self.rtr("command.sync.backup.warnings", count=len(warnings)))
        self._log_backup_warnings(warnings)
        return runtime.config.sync.backup.confirm_on_warning

    @new_thread(f"{TITLE}-sync")
    def _sync(self, checked: MirrorRuntime, source: CommandSource) -> None:
        server_stopped = False

        def on_server_stopped() -> None:
            nonlocal server_stopped
            server_stopped = True

        with self._report_api_error(source), self._held_runtime(
            checked, source, "sync", lambda: self.rtr("command.sync.fail.task_exist"),
        ) as runtime:
            if runtime is None:
                return
            try:
                self._sync_workflow.run(runtime, source, operator_name(source), on_server_stopped)
            finally:
                # Still under the hold, so the restart is not left to a runtime being replaced.
                if server_stopped and self._unloaded:
                    self.server.logger.warning(self.rtr("command.sync.auto_restart.unloaded", title=False))
                elif server_stopped:
                    self._run_command("start", source, lambda current: self._start(current, source), confirmable=False)

    def history(self, source: CommandSource, context: CommandContext) -> None:
        self._run_command("history", source, lambda runtime: self._history(runtime, source, context))

    def _history(self, runtime: MirrorRuntime, source: CommandSource, context: CommandContext) -> None:
        try:
            records = runtime.history.read()
        except OSError as e:
            self.server.logger.error(e, exc_info=e)
            source.reply(self.rtr("command.history.read_failed"))
            return
        page = Page(records, PAGE_SIZE, f"{self.command_prefix} history")
        page.set_page_index(context)
        for record in page.get_items_on_page():
            source.reply(self._get_history_rtext(record))
        source.reply(page.get_rtext())

    def _get_history_rtext(self, record: SyncRecord) -> RTextBase:
        text = RTextList(self._get_outcome_rtext(record))
        stats = stats_text(self.rtr, record.stats)
        if stats is not None:
            text.append(self.rtr("command.history.record.stats", title=False, stats=stats))
        if record.backup_id is not None:
            text.append(self.rtr("command.history.record.backup", title=False, backup_id=record.backup_id))
        return text

    def _get_outcome_rtext(self, record: SyncRecord) -> RTextBase:
        if record.status == SyncStatus.SUCCESS:
            return self.rtr(
                "command.history.record.success",
                title=False,
                time=record.time,
                operator=record.operator,
                duration=record.duration,
            )
        if record.status == SyncStatus.IDENTICAL:
            return self.rtr(
                "command.history.record.identical",
                title=False,
                time=record.time,
                operator=record.operator,
                duration=record.duration,
            )
        if record.reason is not None:
            return self.rtr(
                "command.history.record.refused",
                title=False,
                time=record.time,
                operator=record.operator,
                reason=render(self.rtr, record.reason),
            )
        return self.rtr(
            "command.history.record.failed",
            title=False,
            time=record.time,
            operator=record.operator,
            exception=record.exception,
        )

    def log_help(self, source: CommandSource, context: CommandContext) -> None:
        self._run_command("log", source, lambda runtime: self._log_help(runtime, source), confirmable=False)

    def _log_help(self, runtime: MirrorRuntime, source: CommandSource) -> None:
        terminal = runtime.subprocess_terminal
        if terminal is None:
            source.reply(self.rtr("command.log.unavailable"))
            return
        remaining = terminal.remaining_log_lines
        if remaining is not None:
            status = self.rtr("command.log.enabled_remaining", title=False, count=remaining)
        else:
            status = self.rtr(f"command.log.{'enabled' if terminal.console_log_enabled else 'disabled'}", title=False)
        source.reply(self.rtr("command.log.status", status=status))
        source.reply(self.rtr("command.log.help"))

    def set_console_log(self, source: CommandSource, context: CommandContext, enabled: bool) -> None:
        self._run_command("log", source, lambda runtime: self._set_console_log(runtime, source, enabled), confirmable=False)

    def _set_console_log(self, runtime: MirrorRuntime, source: CommandSource, enabled: bool) -> None:
        terminal = runtime.subprocess_terminal
        if terminal is None:
            source.reply(self.rtr("command.log.unavailable"))
            return
        terminal.set_console_log(enabled)
        terminal.reset_log_limit()
        source.reply(self.rtr("command.log.set_enable" if enabled else "command.log.set_disable"))

    def set_console_log_limit(self, source: CommandSource, context: CommandContext) -> None:
        count: int = context["count"]
        self._run_command("log", source, lambda runtime: self._set_console_log_limit(runtime, source, count), confirmable=False)

    def _set_console_log_limit(self, runtime: MirrorRuntime, source: CommandSource, count: int) -> None:
        terminal = runtime.subprocess_terminal
        if terminal is None:
            source.reply(self.rtr("command.log.unavailable"))
            return
        if count < 1:
            source.reply(self.rtr("command.log.invalid_count"))
            return
        terminal.set_console_log_limit(count)
        source.reply(self.rtr("command.log.enabled_count", count=count))

    def mirror_input(self, source: CommandSource, context: CommandContext) -> None:
        self._run_command("input", source, lambda runtime: self._mirror_input(runtime, source, context["cmd"]), confirmable=False)

    def _mirror_input(self, runtime: MirrorRuntime, source: CommandSource, command: str) -> None:
        terminal = runtime.subprocess_terminal
        if terminal is None:
            source.reply(self.rtr("command.input.unavailable"))
            return
        with self._report_api_error(source):
            snapshot = runtime.controller.status()
            if snapshot.state is ServerState.UNKNOWN:
                source.reply(self.rtr("command.input.unknown"))
                return
            if not terminal.alive:
                # Pipes closed with the root process, but its children may still run (a lost console).
                source.reply(self.rtr("command.input.no_console" if snapshot.evidence.members_alive else "command.input.not_running"))
                return
            if not terminal.send_command(command):
                source.reply(self.rtr("command.input.failed"))
                return
            source.reply(self.rtr("command.input.sent", cmd=command))

    def _on_confirmation_timeout(self, task: ConfirmationTask) -> None:
        task.source.reply(self.rtr("command.confirm.timeout", action=task.action))

    def confirm(self, source: CommandSource, context: CommandContext) -> None:
        operator = operator_name(source)
        if not self.confirmations.has(operator):
            if self.confirmations.has_any():
                source.reply(self.rtr("command.confirm.others"))
            else:
                source.reply(self.rtr("command.confirm.none"))
            return
        self.confirmations.confirm(operator)

    def on_info(self, _: PluginServerInterface, info: Info) -> None:
        if info.is_from_server and info.content:
            self._sync_workflow.on_server_output(info.content)

    def on_user_info(self, _: PluginServerInterface, info: Info) -> None:
        """Cancel a player's pending confirmation once they say anything other than a command under this prefix."""
        operator = info.player
        if operator is None or (info.content and info.content.startswith(self.command_prefix)):
            return
        task = self.confirmations.cancel(operator)
        if task is not None:
            self.server.reply(info, self.rtr("command.confirm.cancel", action=task.action))

    def on_unload(self) -> None:
        """Stop adopting and launching, refuse commands, drop pending confirmations and kill the process of the subprocess terminal."""
        with self._lifecycle_lock:
            self._unloaded = True
            self._available = False
        self.confirmations.clear()
        runtime = self._runtime
        if runtime is not None and runtime.subprocess_terminal is not None:
            runtime.subprocess_terminal.forcekill()
