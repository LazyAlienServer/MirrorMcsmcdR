import itertools
import re
from pathlib import Path
from typing import Any, Optional

import pytest
from mcdreforged.api.all import RColor, RText, RTextBase, RTextList
from ruamel.yaml import YAML

from mirror_mcsmcdr.constants import PLUGIN_ID
from mirror_mcsmcdr.server import Action, ActionResult, StatusSnapshot
from mirror_mcsmcdr.server.status import Anomaly, Detail, Evidence, ServerState
from mirror_mcsmcdr.sync.history import SyncStats
from mirror_mcsmcdr.text_utils import _carry_colors, detail_lines, rejection_lines, refusal_lines, stats_text, status_key

LANG_DIR = Path(__file__).resolve().parents[2] / "lang"
Outcome = ActionResult.Outcome


class FakeTr:
    """Renders ``<key name=value ...>`` and records every key asked for."""

    def __init__(self) -> None:
        self.keys: list[str] = []

    def __call__(self, key: str, title: bool = True, **kwargs: Any) -> RTextBase:
        self.keys.append(key)
        return RTextList(f"<{key}", *(RTextList(f" {name}=", value) for name, value in kwargs.items()), ">")


def plain(lines: list[RTextBase]) -> list[str]:
    return [line.to_plain_text() for line in lines]


def snapshot(state: ServerState = ServerState.STOPPED, anomalies: tuple[Anomaly, ...] = (), detail: Optional[Detail] = None) -> StatusSnapshot:
    return StatusSnapshot(state, frozenset(anomalies), Evidence(), detail)


# rtr needs a running MCDR (ServerInterface.si()), so the color carrying it installs is tested on _carry_colors with
# what RTextBase.format makes of a translation, which is how MCDR fills in RText arguments.
_CODE = re.compile("§([0-9a-fr])")
_LEAD = re.compile("^(?:§[0-9a-fr])*")


def colored_parts(fmt: str, **embedded: RTextBase) -> list[tuple[str, str]]:
    """Each part as (text without § codes, the § codes the client starts it with; the last one wins)."""
    result = _carry_colors(RTextBase.format(fmt, **embedded), list(embedded.values()))
    return [
        (_CODE.sub("", legacy), "".join(_CODE.findall(_LEAD.match(legacy).group())))
        for legacy in (child.to_legacy_text() for child in result.children)
    ]


@pytest.mark.parametrize("fmt, embedded, expected", [
    # Embedded text without its own color, and the text after it, take the sentence color.
    ("§cfoo {x} bar", {"x": RText("emb")}, [("foo ", "c"), ("emb", "c"), (" bar", "c")]),
    # A later § code changes the color carried from then on.
    ("§cfoo {x} §bbar {y} baz", {"x": RText("a"), "y": RText("b")},
     [("foo ", "c"), ("a", "c"), (" bar ", "c"), ("b", "b"), (" baz", "b")]),
    # 5a0d301: a part that starts with its own color code keeps it, without the carried code in front.
    ("§cfoo {x}§a bar {y}", {"x": RText("a"), "y": RText("b")}, [("foo ", "c"), ("a", "c"), (" bar ", "a"), ("b", "a")]),
    # An embedded text with its own leading code shows that color, and the sentence goes on in it, as one legacy string would.
    ("§cfoo {x} bar", {"x": RText("§aown")}, [("foo ", "c"), ("own", "ca"), (" bar", "a")]),
    # §r resets: nothing is carried afterwards.
    ("§cfoo §rbar {x} baz", {"x": RText("emb")}, [("foo bar ", "c"), ("emb", ""), (" baz", "")]),
    # A colored embedded text ends with §r: its color does not cross into the text after it.
    ("§cfoo {x} bar", {"x": RText("own", color=RColor.green)}, [("foo ", "c"), ("own", "ca"), (" bar", "")]),
])
def test_carry_colors(fmt, embedded, expected):
    assert colored_parts(fmt, **embedded) == expected


def test_status_key_prefers_first_anomaly():
    assert status_key(snapshot(ServerState.RUNNING)) == "command.state.running"
    both = snapshot(ServerState.RUNNING, (Anomaly.MCDR_MISSING, Anomaly.ORPHAN_PROCESS))
    assert status_key(both) == "command.anomaly.orphan_process"


def test_detail_lines():
    tr = FakeTr()
    assert detail_lines(tr, snapshot(ServerState.RUNNING)) == []
    lines = detail_lines(tr, snapshot(ServerState.STARTING, detail=Detail.PORT_CLOSED))
    assert plain(lines) == ["<command.detail.line detail=<command.detail.port_closed>>"]


@pytest.mark.parametrize("command, snap, hint", [
    ("start", snapshot(ServerState.STOPPING, detail=Detail.STOP_PENDING), "command.start.hint.stopping"),
    ("sync", snapshot(ServerState.RUNNING), "command.sync.hint.running"),
    # With an anomaly, the hint for the plain state would be wrong.
    ("sync", snapshot(ServerState.RUNNING, (Anomaly.MCDR_MISSING,), Detail.MCDR_MISSING), None),
    ("stop", snapshot(ServerState.STOPPED), None),
])
def test_refusal_lines(command, snap, hint):
    lines = plain(refusal_lines(FakeTr(), command, snap))
    assert lines[0] == f"<command._execute.fail prompt=<{status_key(snap)}>>"
    assert lines[1:] == plain(detail_lines(FakeTr(), snap)) + ([f"<{hint}>"] if hint else [])


@pytest.mark.parametrize("action, outcome, prompt", [
    (Action.KILL, Outcome.UNSUPPORTED, "command.kill.fail.unsupported"),
    (Action.FORCEKILL, Outcome.UNSUPPORTED, "command.kill.fail.unsupported_force"),
    (Action.START, Outcome.UNSUPPORTED, "command.start.fail.unsupported"),
    (Action.FORCEKILL, Outcome.TARGETS_CHANGED, "command.outcome.targets_changed"),
    (Action.START, Outcome.PATH_NOT_FOUND, "command.outcome.path_not_found"),
])
def test_rejection_lines_prompt(action, outcome, prompt):
    command = "kill" if action is Action.FORCEKILL else action.value
    result = ActionResult(action, snapshot(ServerState.RUNNING, detail=Detail.PANEL), outcome)
    assert plain(rejection_lines(FakeTr(), command, result)) == [f"<command._execute.fail prompt=<{prompt}>>"]


def test_rejection_lines_already_stopping_explains_status():
    snap = snapshot(ServerState.STOPPING, detail=Detail.PORT_RELEASED)
    result = ActionResult(Action.STOP, snap, Outcome.ALREADY_STOPPING)
    assert plain(rejection_lines(FakeTr(), "stop", result)) == [
        "<command._execute.fail prompt=<command.stop.fail.already_stopping>>",
        "<command.detail.line detail=<command.detail.port_released>>",
    ]


@pytest.mark.parametrize("outcome", [Outcome.WRONG_STATE, Outcome.ANOMALY])
def test_rejection_lines_refused_by_status(outcome):
    snap = snapshot(ServerState.STARTING, detail=Detail.START_PENDING)
    result = ActionResult(Action.STOP, snap, outcome)
    assert plain(rejection_lines(FakeTr(), "stop", result)) == plain(refusal_lines(FakeTr(), "stop", snap))


S = "command.sync.stats."


@pytest.mark.parametrize("stats, expected", [
    (SyncStats(), None),
    (SyncStats(skipped=4), f"<{S}skipped count=4>"),
    (SyncStats(deleted_dirs=3), f"<{S}deleted items=<{S}dirs count=3>>"),
    (SyncStats(copied=1, deleted_files=2, deleted_dirs=3, skipped=4),
     f"<{S}copied count=1><{S}separator><{S}deleted items=<{S}files count=2><{S}and><{S}dirs count=3>><{S}separator><{S}skipped count=4>"),
])
def test_stats_text_leaves_out_zero_counts(stats, expected):
    text = stats_text(FakeTr(), stats)
    assert (text.to_plain_text() if text is not None else None) == expected


def lang_keys(name: str) -> set[str]:
    def flatten(node: Any, prefix: str) -> set[str]:
        if isinstance(node, dict):
            return set().union(*(flatten(value, f"{prefix}.{key}" if prefix else str(key)) for key, value in node.items()))
        return {prefix}

    return flatten(YAML(typ="safe").load((LANG_DIR / name).read_text(encoding="utf-8")), "")


def every_produced_key() -> set[str]:
    tr = FakeTr()
    snapshots = [
        snapshot(state, anomalies, detail)
        for state in ServerState
        for anomalies in [()] + [(anomaly,) for anomaly in Anomaly] + [tuple(Anomaly)]
        for detail in [None, *Detail]
    ]
    # The (command, action) pairs the manager reports rejections for; "sync" is only refused by status.
    commands = [("start", Action.START), ("stop", Action.STOP), ("kill", Action.KILL), ("kill", Action.FORCEKILL)]
    for snap in snapshots:
        refusal_lines(tr, "sync", snap)
        for (command, action), outcome in itertools.product(commands, Outcome):
            if outcome is not Outcome.ACCEPTED:
                rejection_lines(tr, command, ActionResult(action, snap, outcome))
    stats_text(tr, SyncStats(copied=1, deleted_files=1, deleted_dirs=1, skipped=1))
    return set(tr.keys)


@pytest.mark.parametrize("lang", ["en_us.yml", "zh_cn.yml"])
def test_every_produced_key_is_translated(lang):
    missing = {key for key in every_produced_key() if f"{PLUGIN_ID}.{key}" not in lang_keys(lang)}
    assert missing == set()
