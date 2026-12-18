"""The pip/pipx package must ship every Python package in the repo."""
import re
from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib")    # Python 3.11+

ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_lists_every_package():
    # Listing py-modules turns off setuptools' package discovery; a package missing
    # here is missing from the wheel, and a pipx install crashes on start.
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    listed = set(cfg["tool"]["setuptools"]["packages"])
    on_disk = {".".join(p.parent.relative_to(ROOT).parts)
               for p in (ROOT / "tsconverter").rglob("__init__.py")}
    assert on_disk <= listed, f"add to pyproject.toml packages: {sorted(on_disk - listed)}"


def test_translations_ship_in_the_package_and_the_build():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "locales/*.json" in cfg["tool"]["setuptools"]["package-data"]["tsconverter"]
    assert "'locales'" in (ROOT / "TSConverter.spec").read_text(encoding="utf-8")


def test_open_with_offers_every_type_the_app_takes():
    # Explorer's "Open with" lists the app only for the types setup and the Store
    # package register; one added to the app alone would never show it there.
    from app import SUPPORTED_EXTS
    iss = (ROOT / "installer.iss").read_text(encoding="utf-8")
    msix = (ROOT / "packaging" / "AppxManifest.xml").read_text(encoding="utf-8")
    assert sorted(re.findall(r"Classes\\(\.\w+)\\OpenWithProgids", iss)) == sorted(SUPPORTED_EXTS)
    assert sorted(re.findall(r"<uap:FileType>(\.\w+)<", msix)) == sorted(SUPPORTED_EXTS)
