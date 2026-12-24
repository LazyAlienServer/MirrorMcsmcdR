import inspect
import typing
from pathlib import Path

import pytest
from mcdreforged.api.all import Serializable
from ruamel.yaml import YAML

from mirror_mcsmcdr.config import MirrorConfig

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "mirror_mcsmcdr" / "config" / "templates"
LANGUAGES = ("zh_cn", "en_us")


def _load(lang: str) -> dict:
    with (TEMPLATE_DIR / f"{lang}.yml").open(encoding="utf8") as file:
        return YAML(typ="safe").load(file)


def _flatten(node: dict, prefix: str = "") -> dict[str, object]:
    flat: dict[str, object] = {}
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            flat.update(_flatten(value, f"{path}."))
        else:
            flat[path] = value
    return flat


def _field_paths(cls: type, prefix: str = "") -> list[str]:
    paths = []
    for name, annotation in cls.get_field_annotations().items():
        path = f"{prefix}{name}"
        paths.append(path)
        # Python 3.10 reports parameterized generics such as list[str] as classes, which issubclass rejects.
        if typing.get_origin(annotation) is None and inspect.isclass(annotation) and issubclass(annotation, Serializable):
            paths += _field_paths(annotation, f"{path}.")
    return paths


def _get(node: dict, path: str) -> tuple[bool, object]:
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return False, None
        node = node[key]
    return True, node


def test_templates_identical_apart_from_comments():
    zh, en = (_flatten(_load(lang)) for lang in LANGUAGES)
    diff = [
        f"{path}: zh_cn={zh.get(path, '<missing>')!r} en_us={en.get(path, '<missing>')!r}"
        for path in sorted(zh.keys() | en.keys())
        if zh.get(path, KeyError) != en.get(path, KeyError)
    ]
    assert not diff, "templates differ:\n" + "\n".join(diff)


@pytest.mark.parametrize("lang", LANGUAGES)
def test_template_matches_config_class(lang):
    template = _load(lang)
    # MultiConfigLoader uses the first entry as the annotated base mirror config.
    prefix, entry = next(iter(template.items()))
    assert len(template) == 1, f"{lang}.yml: expected one mirror entry, got {list(template)}"

    missing = [path for path in _field_paths(MirrorConfig) if not _get(entry, path)[0]]
    assert not missing, f"{lang}.yml {prefix}: config fields without a template entry: {missing}"

    known = set(_field_paths(MirrorConfig))
    unknown = [path for path in _flatten(entry) if path not in known]
    assert not unknown, f"{lang}.yml {prefix}: template keys not in MirrorConfig: {unknown}"

    MirrorConfig.deserialize(entry, error_at_missing=True, error_at_redundancy=True)
