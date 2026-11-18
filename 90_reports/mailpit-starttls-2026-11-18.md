# Mailpit STARTTLS: Live Verification

Date: 2026-11-18, Europe/Vienna.

## Verified

- Destination: Windows Mailpit, `192.168.0.11:1025`.
- Sender: `monitor@watch.me`; recipient: `operator@watch.me`.
- Windows generated the CSR. OpenSSL verified its signature (RSA 3072, SHA-256).
- The dedicated local CA signed a server-only certificate for IP SAN `192.168.0.11`.
- Certificate expires on 2027-11-18. No server private key was transferred to the Mac.
- A synthetic alert sent through the watch.me sender with an explicit trusted CA was accepted.
- A separate SMTP probe, without sending another message, received `530 5.7.0 Must issue a STARTTLS command first` for MAIL before TLS.
- Verified TLS version: `TLSv1.3`; cipher: `TLS_AES_128_GCM_SHA256`.
- The peer certificate SHA-256 matched the signed `server.pem`:
  `1e:4b:ee:c8:6b:b3:a7:a8:b3:37:99:47:f5:66:98:fc:c8:8e:9c:92:3a:bd:f0:83:9b:53:b8:10:e6:0a:6c:1a`.

## Activation

The local, gitignored `data/watch.me.mailpit.json` now requires STARTTLS with
`ca_file: mailpit-ca/ca.pem`. watch.me was restarted on `127.0.0.1:5173`.
The startup log confirms `verified STARTTLS required`.
Persistent SMTP receipts increased from 71 to 77 after this restart, confirming
six additional automatic deliveries with the required-TLS configuration.
The synthetic test used an isolated in-memory database, not the live inventory.

## Repeatable Checks

Certificate chain, role and exact IP, without a network connection:

```bash
openssl verify -CAfile data/mailpit-ca/ca.pem -purpose sslserver -verify_ip 192.168.0.11 data/mailpit-signed/server.pem
```

An explicit test sends one additional synthetic email:

```bash
WATCH_ME_MAILPIT_HOST=192.168.0.11 .venv/bin/python -m watch_me.alert_email --test --tls-ca data/mailpit-ca/ca.pem
```

## Limits

SMTP acceptance is not proof that a person read the message. TLS protects the
connection, not the stored Mailpit mailbox. SMTP client authentication is not
configured; retain the Windows firewall restriction to the watch.me Mac.
No system-wide trust settings were changed. CA material and runtime settings
remain local, outside Git. Monitoring/poller health is independent of SMTP health.
