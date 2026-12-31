import stat
import subprocess
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from mitmproxy.certs import CertStore

from daemon.capture import ca


def test_creates_a_private_ec_ca(tmp_path: Path) -> None:
    directory = tmp_path / "ca"
    authority = ca.create(directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / ca.KEY_FILE).stat().st_mode) == 0o600
    assert b"PRIVATE KEY" not in authority.cert_file.read_bytes()
    public = authority.certificate.public_key()
    assert isinstance(public, ec.EllipticCurvePublicKey)
    assert public.curve.name == "secp256r1"
    constraints = authority.certificate.extensions.get_extension_for_class(x509.BasicConstraints)
    assert constraints.value.ca and constraints.critical
    assert authority.name.startswith("Sayl local CA ")
    assert len(authority.fingerprint) == 64


def test_never_replaces_an_existing_ca(tmp_path: Path) -> None:
    first = ca.ensure(tmp_path)
    assert ca.ensure(tmp_path).fingerprint == first.fingerprint
    with pytest.raises(FileExistsError):
        ca.create(tmp_path)


def test_each_machine_gets_its_own_name(tmp_path: Path) -> None:
    assert ca.create(tmp_path / "a").name != ca.create(tmp_path / "b").name


def test_mitmproxy_signs_with_it(tmp_path: Path) -> None:
    authority = ca.create(tmp_path)
    store = CertStore.from_store(tmp_path, ca.MITMPROXY_BASENAME, 2048)
    assert store.default_ca.fingerprint().hex() == authority.fingerprint  # Loaded, not replaced.
    leaf = store.get_cert("download.example", [x509.DNSName("download.example")]).cert._cert
    public = authority.certificate.public_key()
    assert isinstance(public, ec.EllipticCurvePublicKey)
    public.verify(
        leaf.signature, leaf.tbs_certificate_bytes, ec.ECDSA(hashes.SHA256())
    )  # Raises if mitmproxy signed with anything else.
    assert leaf.issuer == authority.certificate.subject


def test_remove(tmp_path: Path) -> None:
    ca.create(tmp_path)
    CertStore.from_store(tmp_path, ca.MITMPROXY_BASENAME, 2048)
    ca.remove(tmp_path)
    assert ca.load(tmp_path) is None
    assert not list(tmp_path.glob("mitmproxy-*"))


def test_harden_repairs_loose_modes(tmp_path: Path) -> None:
    directory = tmp_path / "ca"
    ca.create(directory)
    (directory / ca.KEY_FILE).chmod(0o644)
    (directory / "installed.json").write_text("{}")
    (directory / "installed.json").chmod(0o664)
    directory.chmod(0o755)
    ca.ensure(directory)  # Every start goes through here.
    assert directory.stat().st_mode & 0o777 == 0o700
    assert ca.private_key_mode(directory) == 0o600
    assert (directory / "installed.json").stat().st_mode & 0o777 == 0o600
    assert (directory / ca.CERT_FILE).stat().st_mode & 0o777 == 0o644  # Public on purpose.
    assert ca.harden(directory) == []


def test_harden_refuses_a_symlinked_key(tmp_path: Path) -> None:
    directory = tmp_path / "ca"
    ca.create(directory)
    elsewhere = tmp_path / "other.pem"
    (directory / ca.KEY_FILE).rename(elsewhere)
    (directory / ca.KEY_FILE).symlink_to(elsewhere)
    with pytest.raises(PermissionError):
        ca.harden(directory)


def test_cannot_sign_for_the_api_hosts(tmp_path: Path) -> None:
    """Checked by OpenSSL: a stolen key still cannot impersonate the constrained hosts."""
    authority = ca.create(tmp_path / "ca")
    store = CertStore.from_store(tmp_path / "ca", ca.MITMPROXY_BASENAME, 2048)
    results = {}
    for host in ("api.anthropic.com", "github.com"):
        leaf = tmp_path / f"{host}.pem"
        leaf.write_bytes(store.get_cert(host, [x509.DNSName(host)]).cert.to_pem())
        done = subprocess.run(  # noqa: S603
            ["openssl", "verify", "-CAfile", str(authority.cert_file), str(leaf)],  # noqa: S607
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        results[host] = (done.returncode, done.stdout + done.stderr)
    assert results["github.com"][0] == 0, results
    assert results["api.anthropic.com"][0] != 0
    assert "excluded subtree" in results["api.anthropic.com"][1]
