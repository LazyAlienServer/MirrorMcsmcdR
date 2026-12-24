from typing import TYPE_CHECKING, Optional

from mirror_mcsmcdr.manager import MultiMirrorManager

if TYPE_CHECKING:
    from mcdreforged.api.all import PluginServerInterface

# Not named "manager": the import above already binds that name to the submodule.
_mirrors: Optional[MultiMirrorManager] = None


def on_load(server: "PluginServerInterface", prev_module: object) -> None:
    global _mirrors
    _mirrors = MultiMirrorManager(server)


def on_unload(server: "PluginServerInterface") -> None:
    if _mirrors is not None:
        _mirrors.on_unload()
