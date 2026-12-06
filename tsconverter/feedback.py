"""Send-feedback link: a Google Form (anonymous; users need no account). Stdlib only."""
from __future__ import annotations

import platform
import sys
import urllib.parse

# The form's "Get pre-filled link", with the sample answers replaced by {version}
# and {os}. Empty hides every feedback entry point. installer.iss has its own
# copy (FeedbackUrl) for the uninstall survey.
FORM_URL = ("https://docs.google.com/forms/d/e/"
            "1FAIpQLSfWqDBaixb86yIZpCTIWi7qgdc51QH50MmLIRZjrljdROA5mQ/viewform"
            "?usp=pp_url&entry.645232226={version}&entry.841044536={os}")


def os_name() -> str:
    """platform.platform(), but Windows 11 says 11 (Python before 3.12 calls it 10)."""
    name = platform.platform()
    if hasattr(sys, "getwindowsversion"):
        v = sys.getwindowsversion()
        if v.product_type == 1 and v.platform_version[2] >= 22000:   # a PC, not a server
            name = name.replace("Windows-10-", "Windows-11-", 1)
    return name


def form_url(app_version: str) -> str:
    """Feedback form with the app version and OS prefilled ("" while unconfigured)."""
    q = urllib.parse.quote
    return FORM_URL.format(version=q(app_version), os=q(os_name()))
