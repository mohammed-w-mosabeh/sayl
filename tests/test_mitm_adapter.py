import subprocess
import sys

import mitmproxy.version
import pytest
from mitmproxy.proxy.layers.http import HttpStream

from daemon.capture import mitm_adapter


def test_pin_matches_the_installed_version() -> None:
    assert mitmproxy.version.VERSION == mitm_adapter.SUPPORTED_VERSION
    mitm_adapter.check_version()


def test_install_refuses_any_other_version(monkeypatch: pytest.MonkeyPatch) -> None:
    original = HttpStream.start_response_stream
    monkeypatch.setattr(mitmproxy.version, "VERSION", "12.3.2")
    with pytest.raises(RuntimeError, match=r"supports mitmproxy 12\.3\.1 only, found 12\.3\.2"):
        mitm_adapter.install()
    assert HttpStream.start_response_stream is original


def test_capture_never_loads_tornado() -> None:
    """mitmproxy pins an old one, for its web page only. See docs/SECURITY_REVIEW.md."""
    code = "import sys, daemon.capture.run; sys.exit('tornado' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603
