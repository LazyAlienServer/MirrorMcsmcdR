from typing import Any, Optional, Protocol

from mcdreforged.api.all import RTextBase, RTextList, ServerInterface, RAction
from mirror_mcsmcdr.constants import PLUGIN_ID, REPLY_TITLE, TITLE
from mirror_mcsmcdr.server import Action, ActionResult, StatusSnapshot
from mirror_mcsmcdr.sync.history import SyncStats


class Translator(Protocol):
    """The rtr of a mirror manager, which fills in its prefix and server name."""

    def __call__(self, key: str, title: bool = True, **kwargs: Any) -> RTextBase:
        ...


def rtr(key: str, title: bool = True, **kwargs: Any) -> RTextBase:
    """
    Translate ``key`` within this plugin's translations.

    :param title: Whether to put the plugin title in front.
    """
    text = ServerInterface.si().rtr(f"{PLUGIN_ID}.{key}", **kwargs)
    return RTextList(REPLY_TITLE + " ", text) if title else text


def help_msg(server_name: str, prefix: str) -> RTextList:
    """The help text for the commands under ``prefix``; each line runs its command when clicked."""
    server = ServerInterface.psi()
    msg = RTextList(server.rtr(PLUGIN_ID+".command.help.info", TITLE=TITLE, VERSION=server.get_self_metadata().version))
    for command in ["help", "reload", "status", "start", "stop", "kill", "recover", "sync", "history", "log", "input"]:
        msg.append("\n", server.rtr(PLUGIN_ID+".command.help."+command, prefix=prefix, server_name=server_name).set_click_event(RAction.run_command, f"{prefix} {command}"))
    return msg


_HINTS = {
    "start": {"stopping"},
    "stop": {"starting"},
    "sync": {"running", "starting", "stopping"},
}


def status_key(snapshot: StatusSnapshot) -> str:
    """The translation key for what matters most about the status."""
    return f"command.{'anomaly' if snapshot.anomalies else 'state'}.{snapshot.label}"


def detail_lines(tr: Translator, snapshot: StatusSnapshot) -> list[RTextBase]:
    """Why the status is what it is and what can be done; empty for a plain running or stopped server."""
    if snapshot.detail is None:
        return []
    detail = tr(f"command.detail.{snapshot.detail.value}", title=False).to_legacy_text()
    return [tr("command.detail.line", title=False, detail=detail)]


def refusal_lines(tr: Translator, command: str, snapshot: StatusSnapshot) -> list[RTextBase]:
    """The reply to ``command`` refused because of the status: the status, its detail and what to do instead."""
    lines = [tr("command._execute.fail", prompt=tr(status_key(snapshot), title=False).to_legacy_text())]
    lines += detail_lines(tr, snapshot)
    if not snapshot.anomalies and snapshot.state.value in _HINTS.get(command, ()):
        lines.append(tr(f"command.{command}.hint.{snapshot.state.value}", title=False))
    return lines


def stats_text(tr: Translator, stats: SyncStats) -> Optional[RTextBase]:
    """What a sync did, leaving out the counts that are 0; None if all are."""

    def part(key: str, **kwargs: Any) -> RTextBase:
        # Kept as translations, so each recipient reads them in its own language.
        return tr(f"command.sync.stats.{key}", title=False, **kwargs)

    parts = []
    if stats.copied:
        parts.append(part("copied", count=stats.copied))
    deleted = [part(kind, count=count) for kind, count in (("files", stats.deleted_files), ("dirs", stats.deleted_dirs)) if count]
    if deleted:
        parts.append(part("deleted", items=RTextBase.join(part("and"), deleted)))
    if stats.skipped:
        parts.append(part("skipped", count=stats.skipped))
    return RTextBase.join(part("separator"), parts) if parts else None


def rejection_lines(tr: Translator, command: str, result: ActionResult) -> list[RTextBase]:
    """The reply to ``command`` when it was not carried out."""
    outcome = result.outcome
    if outcome in (ActionResult.Outcome.WRONG_STATE, ActionResult.Outcome.ANOMALY):
        return refusal_lines(tr, command, result.snapshot)
    if outcome is ActionResult.Outcome.UNSUPPORTED:
        # With a panel, kill is supported but forcekill is not.
        key = f"command.{command}.fail.unsupported" + ("_force" if result.action is Action.FORCEKILL else "")
    elif outcome is ActionResult.Outcome.ALREADY_STOPPING:
        prompt = tr("command.stop.fail.already_stopping", title=False).to_legacy_text()
        return [tr("command._execute.fail", prompt=prompt), *detail_lines(tr, result.snapshot)]
    else:
        key = f"command.outcome.{outcome.value}"
    return [tr("command._execute.fail", prompt=tr(key, title=False).to_legacy_text())]
