"""How Sayl's own connections verify TLS, and which proxy variables they may follow.

Sayl trusts what the system trusts, so a site behind a company CA works here as it does in curl.
certifi is only the fallback for a system without a readable store. An explicit SSL_CERT_FILE
adds to the system store and never replaces it, so a leaked variable cannot break a download.
"""

import os
import ssl
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from urllib.parse import urlsplit

import certifi

# Debian/Ubuntu/Arch/Alpine, Fedora/RHEL, openSUSE, and OpenSSL's own default.
SYSTEM_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)
PROXY_VARIABLES = (
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
)
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def system_bundle(candidates: tuple[str, ...] = SYSTEM_BUNDLES) -> str | None:
    return next((path for path in candidates if os.access(path, os.R_OK)), None)


def ssl_context() -> ssl.SSLContext:
    """A verifying client context on the system store."""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=system_bundle() or certifi.where())
    return context


def openssl_store_usable(paths: ssl.DefaultVerifyPaths | None = None) -> bool:
    """Does OpenSSL's default location hold roots? yt-dlp can only choose that or certifi."""
    found = paths or ssl.get_default_verify_paths()
    if found.cafile:
        return True
    return bool(found.capath) and any(Path(found.capath).glob("*.0"))


def loopback_port(proxy: str) -> int | None:
    """The port of a proxy URL on this machine, or None."""
    try:
        parts = urlsplit(proxy if "://" in proxy else f"//{proxy}")
        return parts.port if (parts.hostname or "") in LOOPBACK else None
    except ValueError:
        return None


def variables_on_port(env: Mapping[str, str], port: int) -> list[str]:
    return [name for name in PROXY_VARIABLES if loopback_port(env.get(name, "")) == port]


def drop_own_proxy(env: MutableMapping[str, str], capture_port: int) -> list[str]:
    """Forget proxy variables that lead to sayl-capture. A person's real proxy is kept."""
    names = variables_on_port(env, capture_port)
    for name in names:
        del env[name]
    return names
