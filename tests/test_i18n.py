"""Every text the interface translates has a translation in each language, with the same
{placeholders}: a missing one would show English, a wrong one would crash .format()."""
import ast
import re
from pathlib import Path

import pytest

from tsconverter import i18n

APP = Path(__file__).resolve().parents[1] / "app.py"


def source_texts() -> set:
    """The English texts passed to _() and N_() in app.py."""
    texts = set()
    for node in ast.walk(ast.parse(APP.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("_", "N_") and node.args
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            texts.add(node.args[0].value)
    return texts


def placeholders(text: str) -> set:
    return set(re.findall(r"\{\w*\}", text))


@pytest.mark.parametrize("code", [c for c in i18n.LANGUAGES if c != "en"])
def test_catalog_is_complete(code):
    catalog = i18n.catalog(code)
    texts = source_texts()
    missing = sorted(t for t in texts if not catalog.get(t))
    assert not missing, f"{code}: {len(missing)} untranslated, e.g. {missing[:5]}"
    for en in texts:
        assert placeholders(catalog[en]) == placeholders(en), (code, en, catalog[en])
    stale = sorted(set(catalog) - texts)
    assert not stale, f"{code}: texts no longer in app.py: {stale[:5]}"


def test_english_needs_no_catalog():
    assert i18n.set_language("en") == "en" and i18n._("Start") == "Start"
