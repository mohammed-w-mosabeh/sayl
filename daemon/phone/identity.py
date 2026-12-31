"""This computer's key, and what counts as a phone's. Both sides pin the other's public key.

No authority signs anything: a certificate only carries a key through TLS. A side is known by the
SHA-256 of that key (its SubjectPublicKeyInfo), in base64url without padding.
"""

import base64
import datetime
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

FILE = "phone-identity.pem"
VALIDITY = datetime.timedelta(days=365 * 30)
MAX_CERTIFICATE = 4096


def fingerprint(certificate: x509.Certificate) -> str:
    key = certificate.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.urlsafe_b64encode(hashlib.sha256(key).digest()).rstrip(b"=").decode()


@dataclass(frozen=True)
class Identity:
    file: Path  # Key and certificate, mode 0600.
    fingerprint: str

    @property
    def short(self) -> str:
        """Tells two computers on one network apart. Not a secret, and not proof of anything."""
        return self.fingerprint[:8]


def create_pem(name: str) -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    start = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + VALIDITY)
        .sign(key, hashes.SHA256())
    )
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ) + certificate.public_bytes(serialization.Encoding.PEM)


def ensure(data: Path) -> Identity:
    file = data / FILE
    try:
        descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        file.chmod(0o600)
    else:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(create_pem("Sayl"))
    return Identity(file, fingerprint(x509.load_pem_x509_certificate(file.read_bytes())))


def phone_certificate(der: bytes) -> x509.Certificate:
    """The certificate a phone sends to pair. Raises ValueError unless it is one we can pin."""
    if len(der) > MAX_CERTIFICATE:
        raise ValueError("the certificate is too large")
    certificate = x509.load_der_x509_certificate(der)
    key = certificate.public_key()
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("the key must be EC P-256")
    # The signature says nothing: some phones' keystores leave a dummy there. That the phone has
    # the key is proven by every TLS handshake.
    if certificate.issuer != certificate.subject:
        raise ValueError("the certificate must be the phone's own")
    now = datetime.datetime.now(datetime.UTC)
    if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
        raise ValueError("the certificate is not valid now: check the clocks")
    return certificate
