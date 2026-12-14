"""Reads the config of the mirror's MCDR, which is not the MCDR running this plugin."""
from pathlib import Path
from typing import Any, Optional

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

# mcdreforged core_constant.CONFIG_FILE_PATH: what MCDR reads unless --config names another file.
CONFIG_FILE = "config.yml"


class MCDRConfigError(Exception):
    """The mirror's MCDR config cannot be used."""

    def __init__(self, path: Path, error: Optional[Exception]) -> None:
        """:param error: Why the file cannot be read; None if it was read but holds no mapping."""
        super().__init__(f"{path}: {error if error is not None else 'not a mapping'}")
        self.path = path
        self.error = error


def read_mcdr_config(path: Path) -> dict[str, Any]:
    """
    Read an MCDR config file.

    :raises MCDRConfigError: The file cannot be read or holds no mapping.
    """
    try:
        with path.open("r", encoding="utf8") as file:
            data = YAML(typ="safe").load(file)
    except (OSError, UnicodeDecodeError, YAMLError) as e:
        raise MCDRConfigError(path, e) from e
    if not isinstance(data, dict):
        raise MCDRConfigError(path, None)
    return data
