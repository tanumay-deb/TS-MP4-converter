"""Interface translations.

The English text is the key: _("Start") gives the chosen language's text, or the English
when its catalog lacks one. Catalogs are locales/<code>.json, {English: translation}; the
first versions were machine-made, so corrections are welcome. tests/test_i18n.py checks
that every _() text in app.py has a translation with the same {placeholders}.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path

# Settings > Language, each in its own language (plus "Same as Windows").
LANGUAGES = {"en": "English", "de": "Deutsch", "es": "Español", "hi": "हिन्दी",
             "pt": "Português"}
_DIR = Path(__file__).resolve().parent / "locales"      # also in the frozen build (spec)
_catalog: dict = {}
language = "en"


def windows_language() -> str:
    """Windows' display language when we have it, else English."""
    if os.name == "nt":
        try:
            primary = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
            return {0x07: "de", 0x0A: "es", 0x39: "hi", 0x16: "pt"}.get(primary, "en")
        except (AttributeError, OSError):
            pass
    return "en"


def catalog(code: str) -> dict:
    try:
        data = json.loads((_DIR / f"{code}.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set_language(code: str) -> str:
    """Use code ("system": Windows' language); returns the language now in use."""
    global _catalog, language
    language = code if code in LANGUAGES else windows_language()
    _catalog = catalog(language) if language != "en" else {}
    return language


def _(text: str) -> str:
    return _catalog.get(text) or text
