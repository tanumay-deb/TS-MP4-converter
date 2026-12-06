"""Feedback form link: hidden until configured; version + OS prefilled and URL-encoded."""
from types import SimpleNamespace

import pytest

from tsconverter import feedback


def test_form_url_empty_until_configured(monkeypatch):
    monkeypatch.setattr(feedback, "FORM_URL", "")
    assert feedback.form_url("1.7.3") == ""


def test_form_url_prefills_version_and_os(monkeypatch):
    monkeypatch.setattr(feedback, "FORM_URL",
                        "https://f.example/viewform?usp=pp_url&entry.1={version}&entry.2={os}")
    monkeypatch.setattr(feedback.platform, "platform", lambda: "Windows-11 build")
    assert feedback.form_url("1.7.3") == \
        "https://f.example/viewform?usp=pp_url&entry.1=1.7.3&entry.2=Windows-11%20build"


@pytest.mark.parametrize("build, product_type, shown", [
    (26300, 1, "Windows-11-10.0.26300-SP0"),   # Windows 11 PC
    (19045, 1, "Windows-10-10.0.19045-SP0"),   # Windows 10 PC
    (26100, 3, "Windows-10-10.0.26100-SP0"),   # Windows Server 2025 is not Windows 11
])
def test_windows_11_is_not_called_10(monkeypatch, build, product_type, shown):
    # Python before 3.12 calls Windows 11 "Windows-10"; Windows 11 starts at build 22000.
    monkeypatch.setattr(feedback.platform, "platform", lambda: f"Windows-10-10.0.{build}-SP0")
    win = SimpleNamespace(product_type=product_type, platform_version=(10, 0, build))
    monkeypatch.setattr(feedback.sys, "getwindowsversion", lambda: win, raising=False)
    assert feedback.os_name() == shown
