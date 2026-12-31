"""Sayl's own connections: the system's trust store, and never through its own proxy."""

import asyncio
import os
import ssl
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import yt_dlp
from yt_dlp.networking.exceptions import RequestError

from daemon import net
from daemon.engines.aria2 import Aria2Engine
from daemon.engines.hybrid import HybridEngine
from daemon.engines.ytdlp import YtDlpEngine
from daemon.grabber import Grabber
from tests.test_capture_passthrough import Origin


@pytest.mark.parametrize(
    ("proxy", "port"),
    [
        ("http://127.0.0.1:6972/", 6972),
        ("localhost:6972", 6972),
        ("http://[::1]:6972", 6972),
        ("http://corp.test:6972", None),
        ("http://127.0.0.1:bad", None),
        ("", None),
    ],
)
def test_loopback_port(proxy: str, port: int | None) -> None:
    assert net.loopback_port(proxy) == port


def test_only_our_own_proxy_is_dropped() -> None:
    env = {
        "https_proxy": "http://127.0.0.1:6972/",
        "HTTPS_PROXY": "http://127.0.0.1:6972/",
        "http_proxy": "http://127.0.0.1:3128",
        "ALL_PROXY": "socks5://corp.test:1080",
    }
    assert net.drop_own_proxy(env, 6972) == ["https_proxy", "HTTPS_PROXY"]
    assert set(env) == {"http_proxy", "ALL_PROXY"}


def test_sayld_drops_it_before_anything_else(tmp_path: Path) -> None:
    code = (
        "import os, daemon.main as m; m.main = lambda: print(os.environ.get('https_proxy'));"
        "from daemon import launch; launch.main()"
    )
    env = {**os.environ, "HOME": str(tmp_path), "https_proxy": "http://127.0.0.1:6972"}
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        env.pop(name, None)
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "None"


def test_the_store_falls_back_to_certifi(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", "/nowhere.pem")
    monkeypatch.setenv("SSL_CERT_DIR", "/nowhere")
    monkeypatch.setattr(net, "system_bundle", lambda: None)
    assert net.ssl_context().cert_store_stats()["x509_ca"] > 50


async def test_every_engine_trusts_a_ca_from_the_system_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A company CA in the system store. certifi does not know it; curl and Sayl must."""
    origin = Origin(tmp_path)
    await origin.start()
    monkeypatch.setattr(net, "system_bundle", lambda: str(origin.ca_file))
    grabber = Grabber()
    clients = [HybridEngine(None).client, Aria2Engine(tmp_path).client, grabber.client]  # type: ignore[arg-type]
    try:
        for client in clients:
            # The origin hangs up without answering, which only happens after a good handshake.
            with pytest.raises(httpx.RemoteProtocolError):
                await client.get(f"https://localhost:{origin.port}/")
    finally:
        for client in clients:
            await client.aclose()
        await origin.stop()


def test_ytdlp_uses_the_system_store_and_the_outbound_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = YtDlpEngine()
    monkeypatch.setattr("daemon.engines.ytdlp.openssl_store_usable", lambda: True)
    assert engine._network() == {"compat_opts": ["no-certifi"]}
    monkeypatch.setattr("daemon.engines.ytdlp.openssl_store_usable", lambda: False)
    engine.proxy = "http://corp.test:3128"
    assert engine._network() == {"proxy": "http://corp.test:3128"}


def test_openssl_store_needs_real_roots(tmp_path: Path) -> None:
    def paths(cafile: str | None, capath: str | None) -> ssl.DefaultVerifyPaths:
        return ssl.DefaultVerifyPaths(cafile, capath, "", "", "", "")

    assert not net.openssl_store_usable(paths(None, None))
    assert not net.openssl_store_usable(paths(None, str(tmp_path)))
    (tmp_path / "a94d09e5.0").touch()
    assert net.openssl_store_usable(paths(None, str(tmp_path)))
    assert net.openssl_store_usable(paths("/etc/ssl/cert.pem", None))


async def test_real_ytdlp_trusts_a_ca_from_openssls_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hashed directory update-ca-certificates maintains, with a company CA in it."""
    origin = Origin(tmp_path)
    await origin.start()
    store = tmp_path / "certs"
    store.mkdir()
    (store / "company.pem").write_bytes(origin.ca_file.read_bytes())
    rehash = ["openssl", "rehash", str(store)]
    await asyncio.to_thread(subprocess.run, rehash, check=True, capture_output=True)
    url = f"https://localhost:{origin.port}/"

    def fetch() -> str:
        with yt_dlp.YoutubeDL({"quiet": True, **YtDlpEngine()._network()}) as client:
            try:
                client.urlopen(url)
            except RequestError as error:
                return type(error).__name__
        return "answered"

    try:
        monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "missing"))
        assert await asyncio.to_thread(fetch) == "CertificateVerifyError"  # certifi alone.
        monkeypatch.setenv("SSL_CERT_DIR", str(store))
        assert await asyncio.to_thread(fetch) != "CertificateVerifyError"
    finally:
        await origin.stop()
