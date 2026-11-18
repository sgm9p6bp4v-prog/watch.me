from datetime import datetime, timezone
from ipaddress import IPv4Address
import os
from pathlib import Path
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import pytest

from watch_me.mailpit_certificates import CA_CERT, CA_KEY, create_ca, sign_request


@pytest.fixture(scope="module")
def certificate_setup(tmp_path_factory):
    directory = tmp_path_factory.mktemp("mailpit-pki")
    ca_directory = directory / "ca"
    ca = create_ca(ca_directory)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    request = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Requested arbitrary name")])
    ).add_extension(x509.SubjectAlternativeName([x509.DNSName("not-authorized.example")]), critical=False).sign(key, hashes.SHA256())
    request_path = directory / "server.csr"
    request_path.write_bytes(request.public_bytes(serialization.Encoding.PEM).replace(
        b"CERTIFICATE REQUEST", b"NEW CERTIFICATE REQUEST",
    ))
    output_path = directory / "server.pem"
    certificate = sign_request(ca_directory, request_path, output_path)
    key_path = directory / "test-only-server-key.pem"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return directory, ca_directory, ca, key, request_path, output_path, certificate, key_path


def test_ca_and_server_have_narrow_roles_and_no_arbitrary_csr_extensions(certificate_setup):
    _, ca_directory, ca, key, _, output, certificate, _ = certificate_setup
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value == x509.BasicConstraints(ca=True, path_length=0)
    ca.verify_directly_issued_by(ca)
    certificate.verify_directly_issued_by(ca)
    assert certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value == x509.SubjectAlternativeName([
        x509.IPAddress(IPv4Address("192.168.0.11")),
    ])
    assert certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    assert certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value == x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH])
    assert certificate.public_key().public_numbers() == key.public_key().public_numbers()
    assert certificate.not_valid_after_utc <= ca.not_valid_after_utc
    assert certificate.not_valid_before_utc < datetime.now(timezone.utc) < certificate.not_valid_after_utc
    assert b"PRIVATE KEY" not in output.read_bytes()
    if os.name != "nt":
        assert ca_directory.stat().st_mode & 0o077 == 0
        assert (ca_directory / CA_KEY).stat().st_mode & 0o077 == 0


def tls_handshake(certificate_path, key_path, ca_path, host):
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.minimum_version = ssl.TLSVersion.TLSv1_2
    server_context.load_cert_chain(certificate_path, key_path)
    client_context = ssl.create_default_context(cafile=str(ca_path))
    client_context.minimum_version = ssl.TLSVersion.TLSv1_2
    client_input, client_output = ssl.MemoryBIO(), ssl.MemoryBIO()
    server_input, server_output = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_context.wrap_bio(client_input, client_output, server_side=False, server_hostname=host)
    server = server_context.wrap_bio(server_input, server_output, server_side=True)
    done = [False, False]
    for _ in range(30):
        for index, peer in enumerate((client, server)):
            if not done[index]:
                try:
                    peer.do_handshake()
                    done[index] = True
                except ssl.SSLWantReadError:
                    pass
        if client_output.pending:
            server_input.write(client_output.read())
        if server_output.pending:
            client_input.write(server_output.read())
        if all(done):
            return client.version()
    raise AssertionError("In-memory TLS handshake did not finish")


def test_real_tls_handshake_verifies_dedicated_ca_and_exact_ip(certificate_setup, tmp_path):
    _, ca_directory, _, _, _, output, _, key_path = certificate_setup
    assert tls_handshake(output, key_path, ca_directory / CA_CERT, "192.168.0.11") in {"TLSv1.2", "TLSv1.3"}
    with pytest.raises(ssl.SSLCertVerificationError):
        tls_handshake(output, key_path, ca_directory / CA_CERT, "192.168.0.12")
    other_ca = tmp_path / "other-ca"
    create_ca(other_ca)
    with pytest.raises(ssl.SSLCertVerificationError):
        tls_handshake(output, key_path, other_ca / CA_CERT, "192.168.0.11")


def test_existing_ca_and_signed_certificate_are_never_overwritten(certificate_setup):
    _, ca_directory, _, _, request_path, output, _, _ = certificate_setup
    before = (ca_directory / CA_KEY).read_bytes(), output.read_bytes()
    with pytest.raises(FileExistsError):
        create_ca(ca_directory)
    with pytest.raises(FileExistsError):
        sign_request(ca_directory, request_path, output)
    assert before == ((ca_directory / CA_KEY).read_bytes(), output.read_bytes())


def test_signer_rejects_private_keys_and_weak_or_ca_requests(certificate_setup, tmp_path):
    _, ca_directory, _, key, _, _, _, key_path = certificate_setup
    with pytest.raises(ValueError, match="never a private key"):
        sign_request(ca_directory, key_path, tmp_path / "key-certificate.pem")
    for kind in ("weak", "ca"):
        candidate_key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if kind == "weak" else key
        request = x509.CertificateSigningRequestBuilder().subject_name(x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, "Mailpit"),
        ]))
        if kind == "ca":
            request = request.add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        request_path = tmp_path / f"{kind}.csr"
        request_path.write_bytes(request.sign(candidate_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
        with pytest.raises(ValueError, match="3072|CA privileges"):
            sign_request(ca_directory, request_path, tmp_path / f"{kind}.pem")
        assert not (tmp_path / f"{kind}.pem").exists()


def test_windows_request_script_uses_native_crypto_without_downloads():
    script = Path(__file__).resolve().parents[1] / "watch_me/windows/New-MailpitCertificateRequest.ps1"
    source = script.read_text(encoding="utf-8")
    assert "Microsoft Software Key Storage Provider" in source
    assert "Export('PKCS8_PRIVATEKEY', 1)" in source
    assert "SetAccessRuleProtection" in source
    assert "server.csr" in source and "server-key.pem" in source
    for forbidden in ("Invoke-WebRequest", "Invoke-RestMethod", "pip install", "winget", "Set-ExecutionPolicy"):
        assert forbidden not in source
