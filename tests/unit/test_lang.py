import string
from pathlib import Path

import pytest
from ruamel.yaml import YAML

LANG_DIR = Path(__file__).resolve().parents[2] / "lang"
LANGUAGES = ("zh_cn", "en_us")


def _flatten(node: dict, prefix: str = "") -> dict[str, object]:
    flat: dict[str, object] = {}
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{path}."))
        else:
            flat[path] = value
    return flat


def _load(lang: str) -> dict[str, object]:
    with (LANG_DIR / f"{lang}.yml").open(encoding="utf8") as file:
        data = YAML(typ="safe").load(file)
    assert isinstance(data, dict), f"{lang}.yml is not a mapping"
    return _flatten(data)


@pytest.fixture(scope="module")
def translations() -> dict[str, dict[str, object]]:
    return {lang: _load(lang) for lang in LANGUAGES}


def _placeholders(text: str) -> set[str]:
    # MCDR applies translation args with str.format (or RTextBase.format, which follows it),
    # so "{{"/"}}" are literal braces and only real replacement fields count.
    return {field for _, field, _, _ in string.Formatter().parse(text) if field is not None}


def test_leaves_are_strings(translations):
    bad = [f"{lang}: {key} = {value!r}" for lang, flat in translations.items() for key, value in flat.items() if not isinstance(value, str)]
    assert not bad, "non-string translation leaves:\n" + "\n".join(bad)


def test_same_keys(translations):
    zh, en = (set(translations[lang]) for lang in LANGUAGES)
    assert zh == en, (
        f"missing in zh_cn.yml: {sorted(en - zh)}\n"
        f"missing in en_us.yml: {sorted(zh - en)}"
    )


def test_same_placeholders(translations):
    zh, en = (translations[lang] for lang in LANGUAGES)
    mismatched = [
        f"{key}: zh_cn {sorted(_placeholders(zh[key]))} != en_us {sorted(_placeholders(en[key]))}"
        for key in sorted(zh.keys() & en.keys())
        if isinstance(zh[key], str) and isinstance(en[key], str) and _placeholders(zh[key]) != _placeholders(en[key])
    ]
    assert not mismatched, "placeholder mismatch:\n" + "\n".join(mismatched)
