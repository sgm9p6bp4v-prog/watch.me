from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
import os
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


MAILPIT_IP = IPv4Address("192.168.0.11")
CA_NAME = "watch.me dedicated Mailpit CA"
CA_KEY = "ca-key.pem"
CA_CERT = "ca.pem"


def _write_new(path: Path, data: bytes, mode: int) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)


def create_ca(directory: Path) -> x509.Certificate:
    # A fresh private directory prevents accidental rotation of an existing CA.
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CA_NAME)])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=5 * 365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=False, content_commitment=False, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
            encipher_only=False, decipher_only=False,
        ), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    _write_new(directory / CA_KEY, key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ), 0o600)
    _write_new(directory / CA_CERT, certificate.public_bytes(serialization.Encoding.PEM), 0o644)
    return certificate


def sign_request(directory: Path, request_path: Path, output_path: Path) -> x509.Certificate:
    if output_path.exists():
        raise FileExistsError(f"Refusing to replace {output_path}")
    raw_request = request_path.read_bytes()
    if len(raw_request) > 32_768 or b"PRIVATE KEY" in raw_request:
        raise ValueError("Provide only the public server.csr request, never a private key")
    request = x509.load_pem_x509_csr(raw_request)
    if not request.is_signature_valid:
        raise ValueError("The CSR signature is invalid")
    public_key = request.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 3072:
        raise ValueError("The server CSR must use an RSA key of at least 3072 bits")
    if not isinstance(request.signature_hash_algorithm, (hashes.SHA256, hashes.SHA384, hashes.SHA512)):
        raise ValueError("The CSR must be signed with SHA-256 or stronger")
    for extension in request.extensions:
        if isinstance(extension.value, x509.BasicConstraints) and extension.value.ca:
            raise ValueError("The server CSR must not request CA privileges")

    key_path = directory / CA_KEY
    if os.name != "nt" and key_path.stat().st_mode & 0o077:
        raise ValueError("The CA private key must be accessible only to its owner (mode 0600)")
    ca_key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    ca = x509.load_pem_x509_certificate((directory / CA_CERT).read_bytes())
    if not isinstance(ca_key, rsa.RSAPrivateKey) or ca_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    ) != ca.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo):
        raise ValueError("The CA certificate does not match its private key")
    ca.verify_directly_issued_by(ca)
    if not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
        raise ValueError("The signing certificate is not a CA")
    if not ca.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign:
        raise ValueError("The CA certificate does not permit certificate signing")
    now = datetime.now(timezone.utc)
    if not ca.not_valid_before_utc <= now < ca.not_valid_after_utc:
        raise ValueError("The CA certificate is not currently valid")

    # Do not copy arbitrary extensions or identities from an untrusted CSR.
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "watch.me Mailpit Windows")]))
        .issuer_name(ca.subject)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(min(now + timedelta(days=365), ca.not_valid_after_utc))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(MAILPIT_IP)]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False, key_encipherment=True,
            data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
            encipher_only=False, decipher_only=False,
        ), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_new(output_path, certificate.public_bytes(serialization.Encoding.PEM), 0o644)
    return certificate


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a dedicated Mailpit CA and sign a Windows CSR; never imports a server private key.")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-ca", help="Create a new owner-only CA directory on this Mac")
    create.add_argument("--directory", type=Path, required=True)
    sign = commands.add_parser("sign", help="Sign only a public Windows CSR for 192.168.0.11")
    sign.add_argument("--directory", type=Path, required=True)
    sign.add_argument("--csr", type=Path, required=True)
    sign.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "create-ca":
            certificate = create_ca(args.directory)
            print(f"Created dedicated CA: {args.directory / CA_CERT}")
            print("Keep ca-key.pem private on this Mac. Do not transfer it to Windows or commit it to Git.")
        else:
            certificate = sign_request(args.directory, args.csr, args.output)
            print(f"Signed server certificate for {MAILPIT_IP}: {args.output}")
            print("Transfer only this public certificate to Windows.")
        print(f"Certificate SHA-256: {certificate.fingerprint(hashes.SHA256()).hex(':')}")
    except (OSError, ValueError, InvalidSignature, x509.ExtensionNotFound) as exc:
        parser.exit(1, f"Certificate setup failed: {exc}\n")


if __name__ == "__main__":
    main()
