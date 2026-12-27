from mcdreforged.api.all import PluginServerInterface, RTextBase, RTextList
from copy import deepcopy
from pathlib import Path
from mirror_mcsmcdr.config.mirror_config import MirrorConfig
from mirror_mcsmcdr.constants import PLUGIN_ID, REPLY_TITLE
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from typing import Any, Optional, Union
import hashlib
import os
import time


class ConfigFileError(Exception):
    """The plugin's config file is malformed."""

    def __init__(self, path: Path, detail: str) -> None:
        """
        :param detail: What is wrong, with the line and column if they are known.
        """
        super().__init__(f"{path}: {detail}")
        self.path = path
        self.detail = detail


class MultiConfigLoader:
    """Load, validate, merge, and save the annotated plugin YAML config."""

    CONFIG_FILE_NAME = 'config.yml'
    LEGACY_CONFIG_FILE_NAME = 'config.json'
    DEFAULT_CONFIG_DIR = 'mirror_mcsmcdr/config/templates'
    DEFAULT_LANGUAGE = 'en_us'

    def __init__(self, server: PluginServerInterface) -> None:
        self._loaded: Optional[tuple[MirrorConfig, dict[str, dict]]] = None
        self.server = server
        data_folder = Path(server.get_data_folder())
        self.config_path = data_folder / self.CONFIG_FILE_NAME
        self.legacy_config_path = data_folder / self.LEGACY_CONFIG_FILE_NAME

    def load(self) -> None:
        """
        Load all mirror configs, and rewrite the config file with the template's comments when it needs changes.

        :raises ConfigFileError: config.yml is malformed, or it or a legacy config.json does not hold a mapping.
        """
        yaml = self._create_yaml()
        template = self._load_template(yaml)
        user_config, source_path = self._load_user_config()

        schema = MirrorConfig().serialize()
        unknown: dict[str, list[tuple[str, Any]]] = {}
        for prefix, data in user_config.items():
            if not isinstance(data, dict):
                continue
            kept, removed = self._strip_unknown(schema, data)
            if removed:
                user_config[prefix] = kept
                unknown[prefix] = removed

        template_prefix = next(iter(template))
        if user_config:
            first_prefix = next(iter(user_config))
            first_data = user_config[first_prefix]
            parent_config = MirrorConfig.deserialize(self._inherit(MirrorConfig().serialize(), first_data))
            needs_save = parent_config.serialize() != first_data
            if needs_save:
                self.server.logger.info(self._rtr("merged"))
        else:
            first_prefix = template_prefix
            parent_config = MirrorConfig()
            user_config = {first_prefix: parent_config.serialize()}
            first_data = user_config[first_prefix]
            needs_save = True
            if source_path is not None:
                self.server.logger.info(self._rtr("merged"))
        self._loaded = parent_config, user_config

        annotated_first = deepcopy(template[template_prefix])
        self._apply_values(annotated_first, parent_config.serialize())
        needs_save = needs_save or source_path != self.config_path or first_data != annotated_first or bool(unknown)
        if not needs_save:
            return
        export_config = deepcopy(template)
        if template_prefix != first_prefix:
            del export_config[template_prefix]
        export_config[first_prefix] = annotated_first
        self._report_unknown(unknown, source_path)
        if source_path is None:
            self.server.logger.warning(self._rtr("created"))
        else:
            for prefix, config in user_config.items():
                if prefix != first_prefix:
                    export_config[prefix] = deepcopy(config)
        export_config.ca.comment = template.ca.comment
        export_config.ca.end = template.ca.end
        self._save(yaml, export_config)

    def _config(self) -> tuple[MirrorConfig, dict[str, dict]]:
        if self._loaded is None:
            raise RuntimeError("Config not loaded. Call load() first.")
        return self._loaded

    def get_all_prefix(self) -> list[str]:
        _, entries = self._config()
        return list(entries)

    def get_mirror_config(self, command_prefix: str) -> MirrorConfig:
        """
        Return the config of the mirror at ``command_prefix``; values it does not set come from the first mirror's config.

        :raises KeyError: The prefix is not in the loaded config.
        """
        parent, entries = self._config()
        # Merge plain data: a deserialized entry would bring its defaults and override the parent with them.
        return MirrorConfig.deserialize(self._inherit(parent.serialize(), entries[command_prefix]))

    def _rtr(self, key: str, **kwargs: Any) -> RTextBase:
        # Not text_utils.rtr: that import would be circular through the server package.
        return self.server.rtr(f"{PLUGIN_ID}.config_loader.{key}", **kwargs)

    def _report_unknown(self, unknown: dict[str, list[tuple[str, Any]]], source_path: Optional[Path]) -> None:
        """Log the unknown keys about to be removed; a YAML source is backed up first, a legacy JSON one already has a backup."""
        if not unknown:
            return
        for prefix, removed in unknown.items():
            for path, value in removed:
                self.server.logger.warning(self._rtr("unknown_key", prefix=prefix, path=path, value=repr(value)))
        if source_path == self.config_path:
            content = source_path.read_bytes()
            stamp = time.strftime('%Y%m%d-%H%M%S')
            backup_path = source_path.with_name(f"{source_path.name}.{stamp}-{hashlib.sha256(content).hexdigest()[:6]}.bak")
            backup_path.write_bytes(content)
            self.server.logger.warning(self._rtr("backup", path=backup_path))
        count = sum(map(len, unknown.values()))
        self.server.broadcast(RTextList(REPLY_TITLE + " ", self._rtr("unknown_removed", count=count)))

    @classmethod
    def _strip_unknown(cls, schema: dict, data: dict, path: str = '') -> tuple[dict, list[tuple[str, Any]]]:
        """
        Split ``data`` into the keys ``schema`` knows and the keys it does not.

        A dotted key such as ``display.server_name`` is known if its whole path is; it is kept as written.

        :return: The known part, and the unknown keys as (full dotted path, value) pairs.
        """
        kept: dict = {}
        removed: list[tuple[str, Any]] = []
        for key, value in data.items():
            head, _, rest = str(key).partition(".")
            if head not in schema:
                removed.append((f"{path}{key}", value))
                continue
            node = schema[head]
            if rest:
                if not isinstance(node, dict):
                    removed.append((f"{path}{key}", value))
                    continue
                inner_kept, inner_removed = cls._strip_unknown(node, {rest: value}, f"{path}{head}.")
                removed += inner_removed
                if inner_kept:
                    kept[key] = inner_kept[rest]
            elif isinstance(node, dict) and isinstance(value, dict):
                kept[key], inner_removed = cls._strip_unknown(node, value, f"{path}{key}.")
                removed += inner_removed
            else:
                kept[key] = value
        return kept, removed

    def _load_template(self, yaml: YAML) -> CommentedMap:
        lang = self.server.get_mcdr_language()
        template_name = f'{self.DEFAULT_CONFIG_DIR}/{lang}.yml'
        try:
            file = self.server.open_bundled_file(template_name)
        except (FileNotFoundError, KeyError):
            if lang == self.DEFAULT_LANGUAGE:
                raise
            fallback_name = f'{self.DEFAULT_CONFIG_DIR}/{self.DEFAULT_LANGUAGE}.yml'
            file = self.server.open_bundled_file(fallback_name)
        with file:
            return yaml.load(_lf(file.read()))

    def _load_user_config(self) -> tuple[dict[str, dict], Optional[Path]]:
        """
        Read the user config from config.yml, or from a legacy config.json, which is then renamed to a backup.

        :return: The entries by command prefix, and the file they came from; None if there is no config file.
        :raises ConfigFileError: config.yml is malformed, or it or a legacy config.json does not hold a mapping.
        """
        path = self.config_path
        if not path.is_file():
            if self.legacy_config_path.is_file():
                path = self.legacy_config_path
                self.server.logger.warning(self._rtr("legacy_json"))
                config = self.server.load_config_simple("config.json")
                if not isinstance(config, dict):
                    raise ConfigFileError(path, "not a mapping of command prefixes")
                os.rename(path, path.with_suffix('.json.bak'))
                return config, path
            else:
                return {}, None

        yaml = YAML(typ='safe')
        try:
            with path.open('r', encoding='utf8') as file:
                config = yaml.load(file)
        except (ValueError, YAMLError) as e:
            raise ConfigFileError(path, _yaml_error_detail(e)) from e
        # A blank or comment-only file parses as None.
        if config is None:
            return {}, path
        if not isinstance(config, dict):
            raise ConfigFileError(path, "not a mapping of command prefixes")
        return config, path

    @staticmethod
    def _create_yaml() -> YAML:
        yaml = YAML()
        yaml.width = 1048576
        return yaml

    def _save(self, yaml: YAML, data: Union[CommentedMap, dict]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.config_path.with_suffix(".yml.tmp")
        with temp_path.open("w", encoding="utf8", newline="\n") as file:
            yaml.dump(data, file)
        os.replace(temp_path, self.config_path)

    @classmethod
    def _inherit(cls, parent: dict, child: Optional[dict]) -> dict:
        """
        Return ``parent`` with the values of ``child`` on top; only mappings are merged, anything else is replaced.

        A key of ``child`` may be a dotted path: ``display.server_name: x`` is ``display: {server_name: x}``.
        A ``child`` of None adds nothing.
        """
        merged = dict(parent)
        for key, value in (child or {}).items():
            head, _, rest = str(key).partition(".")
            if rest:
                key, value = head, {rest: value}
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = cls._inherit(merged[key], value)
            else:
                merged[key] = value
        return merged

    @classmethod
    def _apply_values(cls, target: dict, values: dict) -> None:
        """Write ``values`` into ``target`` in place, keeping the template comments; keys ``target`` lacks are skipped."""
        for key, value in values.items():
            if key not in target:
                continue
            if isinstance(target[key], dict) and isinstance(value, dict):
                cls._apply_values(target[key], value)
            elif isinstance(target[key], CommentedSeq) and isinstance(value, list) and value:
                # ruamel hangs the next key's comment on the last item, so refill the list instead of replacing it.
                sequence = target[key]
                trailing = sequence.ca.items.pop(len(sequence) - 1, None)
                sequence[:] = value
                if trailing is not None:
                    sequence.ca.items[len(sequence) - 1] = trailing
            else:
                target[key] = value


def _yaml_error_detail(error: Exception) -> str:
    """Say what is wrong and where on one line; the parser's own text spans several and names the file again."""
    if not isinstance(error, MarkedYAMLError) or error.problem_mark is None:
        return " ".join(str(error).split())
    detail = f"line {error.problem_mark.line + 1}, column {error.problem_mark.column + 1}: {error.problem}"
    if error.context and error.context_mark is not None:
        # An unclosed bracket or quote is noticed later than the line to fix.
        detail += f" ({error.context}, line {error.context_mark.line + 1})"
    return detail


def _lf(content: bytes) -> str:
    # A plugin packed from a CRLF checkout bundles CRLF templates; their comments would keep the CR when written back.
    return content.decode('utf8').replace('\r\n', '\n')
