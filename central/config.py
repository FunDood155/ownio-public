"""App-local private CA and explicit LAN, public or tailnet endpoint configuration."""
import ipaddress
import json
import os
import re
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from gateway.state import atomic, ensure_root, private, read_private

ROOT = Path.home() / ".ownio-central"
CONNECTOR_ROOT = Path.home() / ".ownio-connector"
LAN = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
TAILNET = ipaddress.ip_network("100.64.0.0/10")
TAILNET_RESERVED = tuple(ipaddress.ip_network(net) for net in ("100.100.0.0/24", "100.100.100.0/24"))


def address(value):
    ip = ipaddress.IPv4Address(value)
    if not (ip.is_loopback or any(ip in net for net in LAN)):
        raise ValueError("Explicit private IPv4 required")
    return ip


def port_number(value):
    if type(value) is not int or not 1024 <= value <= 65535 or value == 8000:
        raise ValueError("Invalid WSS port")
    return value


def remote_address(value):
    """An explicit public IPv4 or canonical ASCII DNS hostname (not a URL)."""
    if not isinstance(value, str) or len(value) > 253:
        raise ValueError("Invalid advertised address")
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        labels = value.split(".")
        if (len(labels) < 2 or not re.fullmatch(r"[a-z][a-z0-9-]*[a-z0-9]|[a-z]", labels[-1])
                or labels[-1] in {"localhost", "local", "internal", "invalid", "test", "onion"}
                or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                       for part in labels)):
            raise ValueError("Invalid advertised address") from None
        return value
    if not ip.is_global or ip.is_multicast or ip.is_reserved or str(ip) != value:
        raise ValueError("Public IPv4 required")
    return value


def tailnet_ip(value):
    ip = ipaddress.IPv4Address(value)
    if ip not in TAILNET or any(ip in net for net in TAILNET_RESERVED):
        raise ValueError("Tailscale device IPv4 required")
    return ip


def tailnet_address(value):
    try:
        return str(tailnet_ip(value))
    except ValueError:
        host = remote_address(value)
        if not host.endswith(".ts.net") or len(host.split(".")) < 4:
            raise ValueError("Explicit full Tailscale MagicDNS name or device IPv4 required")
        return host


def endpoint(value, *, remote=False, tailnet=False):
    parts = urlsplit(value)
    if (parts.scheme != "wss" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or parts.path != "/connector" or parts.port is None):
        raise ValueError("Invalid WSS endpoint")
    if tailnet:
        if remote:
            raise ValueError("Choose exactly one remote mode")
        host = tailnet_address(parts.hostname)
    elif remote is None:  # transport only: enrollment already validated explicit mode
        try:
            host = str(address(parts.hostname))
        except ValueError:
            try:
                host = tailnet_address(parts.hostname)
            except ValueError:
                host = remote_address(parts.hostname)
    else:
        host = remote_address(parts.hostname) if remote else str(address(parts.hostname))
    port_number(parts.port)
    if value != f"wss://{host}:{parts.port}/connector":
        raise ValueError("Invalid WSS endpoint")
    return value


def fingerprint(pem):
    cert = x509.load_pem_x509_certificate(pem)
    canonical = cert.public_bytes(serialization.Encoding.PEM)
    if pem.replace(b"\r\n", b"\n").strip() != canonical.strip():
        raise ValueError("Exactly one CA certificate required")
    try:
        if not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            raise ValueError("CA certificate required")
    except x509.ExtensionNotFound:
        raise ValueError("CA certificate required") from None
    return cert.fingerprint(hashes.SHA256()).hex()


def provision(root, host, port, *, advertise=None, tailnet=False):
    ip = tailnet_ip(host) if tailnet else address(host)
    if tailnet:
        advertised = tailnet_address(advertise if advertise is not None else str(ip))
        if not advertised.endswith(".ts.net") and advertised != str(ip):
            raise ValueError("Tailnet advertised IPv4 must equal the bind address")
    else:
        advertised = remote_address(advertise) if advertise is not None else str(ip)
    try:
        san = x509.IPAddress(ipaddress.IPv4Address(advertised))
    except ValueError:
        san = x509.DNSName(advertised)
    port_number(port)
    ensure_root(root)
    files = ("ca.pem", "server.key", "server.crt", "listener.json")
    if any(os.path.lexists(root / name) for name in files):
        raise ValueError("Existing TLS configuration; do not overwrite")
    now = datetime.now(timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Ownio Private CA")])
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Ownio Connector")])

    def builder(subject, issuer, public, days):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
            .public_key(public).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=days)))

    ca = (builder(ca_name, ca_name, ca_key.public_key(), 365)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256()))
    leaf = (builder(leaf_name, ca_name, key.public_key(), 365)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([san]), critical=False)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, None, None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256()))
    pem = ca.public_bytes(serialization.Encoding.PEM)
    atomic(root / "ca.pem", pem)
    atomic(root / "server.key", key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    atomic(root / "server.crt", leaf.public_bytes(serialization.Encoding.PEM))
    data = {"host": str(ip), "port": port}
    if advertise is not None or tailnet:
        data["advertise"] = advertised
    if tailnet:
        data["tailnet"] = True
    atomic(root / "listener.json", json.dumps(data).encode())
    return fingerprint(pem)


def listener_config(root):
    ensure_root(root)
    data = json.loads(read_private(root / "listener.json", 1024))
    if not isinstance(data, dict) or set(data) not in ({"host", "port"}, {"host", "port", "advertise"}, {"host", "port", "advertise", "tailnet"}):
        raise ValueError("Invalid listener")
    port_number(data["port"])
    if "tailnet" in data:
        if data["tailnet"] is not True:
            raise ValueError("Invalid tailnet mode")
        ip = tailnet_ip(data["host"])
        advertised = tailnet_address(data["advertise"])
        if not advertised.endswith(".ts.net") and advertised != str(ip):
            raise ValueError("Tailnet bind/advertised IPv4 mismatch")
    else:
        address(data["host"])
        if "advertise" in data:
            remote_address(data["advertise"])
    return data


def listener(root):
    data = listener_config(root)
    return data["host"], data["port"]


def server_tls(root):
    for name in ("server.key", "server.crt"):
        private(root / name)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    data = listener_config(root)
    if "advertise" in data:
        leaf = x509.load_pem_x509_certificate(read_private(root / "server.crt", 16384))
        ca = x509.load_pem_x509_certificate(read_private(root / "ca.pem", 16384))
        fingerprint(read_private(root / "ca.pem", 16384))
        leaf.verify_directly_issued_by(ca)
        try:
            name = x509.IPAddress(ipaddress.IPv4Address(data["advertise"]))
        except ValueError:
            name = x509.DNSName(data["advertise"])
        if name not in leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value:
            raise ValueError("Connector certificate SAN mismatch")
        now = datetime.now(timezone.utc)
        if not all(c.not_valid_before_utc <= now < c.not_valid_after_utc for c in (leaf, ca)):
            raise ValueError("Connector certificate expired or not yet valid")
    context.load_cert_chain(root / "server.crt", root / "server.key")
    return context


def client_tls(pem):
    fingerprint(pem)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=pem.decode("ascii"))
    return context
