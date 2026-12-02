"""Local HTTPS certificate for the phone camera page.

Why: phone browsers only allow camera access on HTTPS (or localhost). So we
make a self-signed certificate for this laptop's Wi-Fi address. The phone
shows a one-time "not private" warning; tap "proceed" and the camera works.
Certs live in `data/certs/`, which git ignores.
"""

import ipaddress
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

CERT_DIR = Path(__file__).resolve().parent.parent / "data" / "certs"


def get_lan_ip() -> str:
    """The laptop's Wi-Fi/LAN address (what a phone on the same Wi-Fi can reach)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))  # UDP "connect" sends nothing; it just picks a route
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def _cert_is_usable(cert_file: Path, key_file: Path, lan_ip: str) -> bool:
    """Reuse the cert only if it covers the current IP and is not about to expire."""
    if not (cert_file.exists() and key_file.exists()):
        return False
    try:
        cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (ValueError, x509.ExtensionNotFound):
        return False
    ips = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
    days_left = (cert.not_valid_after_utc - datetime.now(UTC)).days
    return lan_ip in ips and days_left > 30


def ensure_cert(lan_ip: str, cert_dir: Path = CERT_DIR) -> tuple[Path, Path]:
    """Return (cert_file, key_file), generating them if missing or the Wi-Fi IP changed."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_file, key_file = cert_dir / "cert.pem", cert_dir / "key.pem"
    if _cert_is_usable(cert_file, key_file, lan_ip):
        return cert_file, key_file

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Park Assist (local)")])
    now = datetime.now(UTC)
    ips = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address(lan_ip)}
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), *[x509.IPAddress(ip) for ip in sorted(ips)]]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file
