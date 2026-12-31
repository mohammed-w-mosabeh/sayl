import re

import pytest

from daemon.capture.detect import (
    DEFAULT_BYPASS,
    Request,
    active_bypass,
    builtin_bypass,
    bypass_pattern,
    bypassed,
    clean_bypass,
    ignore_hosts,
    is_download,
    is_interceptable,
    is_media,
    is_media_manifest,
)


def nav(url: str = "https://a.test/f", mode: str | None = "navigate") -> Request:
    return Request("GET", url, mode)


@pytest.mark.parametrize(
    ("request_", "headers", "expected"),
    [
        (nav(), {"content-disposition": "attachment; filename=a.txt"}, True),
        (nav(), {"content-disposition": " Attachment"}, True),
        (nav(), {"content-disposition": 'inline; filename="a.pdf"'}, False),
        (nav("https://a.test/x.iso"), {"content-type": "text/html"}, True),
        (nav("https://a.test/x%2Eiso"), {}, True),
        (nav(), {"content-type": "application/pdf", "content-length": "3000000"}, True),
        (nav(), {"content-type": "application/pdf", "content-length": "100"}, False),
        (nav(), {"content-type": "video/mp4", "content-length": "99999999"}, True),
        (nav(), {"content-type": "image/png", "content-length": "99999999"}, True),
        (nav(), {"content-type": "image/png", "content-length": "1000"}, False),
        (nav(), {"content-type": "text/plain", "content-length": "99999999"}, False),
        (nav(), {"content-type": "font/woff2", "content-length": "99999999"}, False),
        (nav(), {"content-type": "application/json", "content-length": "99999999"}, False),
        (
            nav(),
            {"content-type": "application/vnd.apple.mpegurl", "content-length": "9999999"},
            False,
        ),
        (nav(), {"content-type": "application/octet-stream"}, False),  # No length: unknown size.
        (nav(), {"content-type": "application/octet-stream", "content-length": "x"}, False),
        (nav(), {}, False),
    ],
)
def test_is_download(request_: Request, headers: dict[str, str], expected: bool) -> None:
    assert is_download(request_, headers) is expected


def test_threshold_is_configurable() -> None:
    headers = {"content-type": "application/pdf", "content-length": "500"}
    assert is_download(nav(), headers, threshold=100)


@pytest.mark.parametrize(
    ("request_", "expected"),
    [
        (nav(), True),
        (nav(mode="cors"), False),
        (nav(mode="no-cors"), False),
        (Request("GET", "http://a.test/x", None, accept="text/html,*/*"), True),
        (Request("GET", "http://a.test/x", None, accept="*/*"), False),
        (Request("GET", "https://a.test/x", None, accept="text/html"), False),
    ],
)
def test_only_navigations_are_interceptable(request_: Request, expected: bool) -> None:
    assert is_interceptable(request_) is expected


def test_media() -> None:
    assert is_media_manifest("https://v.test/master.m3u8?x=1", {})
    assert is_media_manifest("https://v.test/x", {"content-type": "application/dash+xml"})
    assert not is_media_manifest("https://v.test/x.mp4", {"content-type": "video/mp4"})
    assert is_media({"content-type": "video/webm"})
    assert not is_media({"content-type": "video/mp2t"})


@pytest.mark.parametrize(
    ("entry", "host", "expected"),
    [
        ("example.com", "example.com:443", True),
        ("example.com", "www.example.com:443", True),
        ("example.com", "notexample.com:443", False),
        ("example.com", "example.com.evil.test:443", False),
        ("*bank*", "online.mybank.test:443", True),
        ("*.internal", "git.internal:8443", True),
        ("*.internal", "internal:8443", False),
    ],
)
def test_bypass_patterns_match_mitmproxy_hosts(entry: str, host: str, expected: bool) -> None:
    pattern = bypass_pattern(entry)
    assert pattern is not None
    assert bool(re.match(pattern, host)) is expected


def test_path_entries_are_checked_per_request() -> None:
    assert bypass_pattern("github.com/login") is None
    assert bypassed("https://github.com/login/oauth", ["github.com/login"])
    assert bypassed("https://github.com/login", ["github.com/login/"])
    assert not bypassed("https://github.com/loginx", ["github.com/login"])
    assert not bypassed("https://github.com/owner/repo", ["github.com/login"])
    assert bypassed("https://api.anthropic.com/v1/messages", DEFAULT_BYPASS)
    assert not bypassed("https://example.com/x", DEFAULT_BYPASS)


def test_default_bypass_compiles() -> None:
    patterns = ignore_hosts([*DEFAULT_BYPASS, "", "  "])
    assert len(patterns) == len(DEFAULT_BYPASS)
    for pattern in patterns:
        re.compile(pattern)


PASSED_THROUGH = [
    "api.anthropic.com", "anthropic.com", "console.anthropic.com", "mcp-proxy.anthropic.com",
    "claude.ai", "downloads.claude.ai", "API.ANTHROPIC.COM",
    "accounts.google.com", "login.microsoftonline.com", "www.paypal.com", "online.mybank.test",
    "aus5.mozilla.org",
]  # fmt: skip
STILL_INTERCEPTED = [
    # Download sites Sayl must keep capturing: never passed through by default.
    "github.com", "objects.githubusercontent.com", "raw.githubusercontent.com", "ghcr.io",
    "registry.npmjs.org", "npmjs.org", "pypi.org", "files.pythonhosted.org", "docker.io",
    "download.docker.com", "dl.google.com", "download.mozilla.org", "deb.debian.org",
    "www.youtube.com", "rr1---sn-25auxa-b156.googlevideo.com", "example.com",
    # Look-alikes of the default entries.
    "anthropic.com.evil.test", "notanthropic.com", "anthropic.co", "claude.ai.evil.test",
    "evilclaude.ai", "claude.aix", "anthropic-com.test",
]  # fmt: skip


@pytest.mark.parametrize("host", PASSED_THROUGH)
def test_default_passthrough_hosts(host: str) -> None:
    assert any(re.match(p, f"{host}:443", re.IGNORECASE) for p in ignore_hosts(DEFAULT_BYPASS))


@pytest.mark.parametrize("host", STILL_INTERCEPTED)
def test_every_other_host_is_still_intercepted(host: str) -> None:
    assert not any(re.match(p, f"{host}:443") for p in ignore_hosts(DEFAULT_BYPASS))
    assert not bypassed(f"https://{host}/file.zip", DEFAULT_BYPASS)


def test_active_bypass_drops_expired_and_malformed_entries() -> None:
    settings = {"capture_bypass_auto": {"on.test": 20, "off.test": 5, "bad.test": "soon"}}
    assert active_bypass(settings, now=10) == {"on.test": 20.0}
    assert active_bypass({"capture_bypass_auto": ["x"]}, now=10) == {}
    assert active_bypass({}, now=10) == {}


@pytest.mark.parametrize(
    ("entry", "stored"),
    [
        (" Example.COM ", "example.com"),
        ("https://Example.com/", "example.com"),
        ("https://example.com:8443/Private?x=1", "example.com/private"),
        ("*.corp.test", "*.corp.test"),
        ("*bank*", "*bank*"),
        ("files.example/private", "files.example/private"),
    ],
)
def test_clean_bypass(entry: str, stored: str) -> None:
    assert clean_bypass(entry) == stored


@pytest.mark.parametrize(
    "entry", ["", "*", "*.*", "a b", 'x"; alert(1)', "http://", "a..b", "é.test", "a" * 300]
)
def test_clean_bypass_refuses(entry: str) -> None:
    with pytest.raises(ValueError, match=r"not a host name|every site"):
        clean_bypass(entry)


def test_built_in_hosts_can_be_switched_off_except_the_api() -> None:
    kept = builtin_bypass({"capture_bypass_off": ["paypal.com", "anthropic.com"]})
    assert "paypal.com" not in kept
    assert "anthropic.com" in kept
    assert builtin_bypass({"capture_bypass_off": "paypal.com"}) == DEFAULT_BYPASS
