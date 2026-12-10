# watch.me 0.1.0-rc.1 - Debian 13 Intel test release

Prerelease for the Lenovo Intel i5 / Debian 13 amd64 server at `192.168.0.100`, using the existing Nginx alongside ping.me. This is a package for target-machine testing, not production certification.

## Download and Install

Use the attached **`watchme-0.1.0-rc.1-debian13-amd64.tar.gz`** and its **`.sha256`** file. GitHub's automatic "Source code" archives do not include the offline dependencies.

[Complete USB / SSH installation guide (Italian)](https://github.com/sgm9p6bp4v-prog/watch.me/blob/v0.1.0-rc.1/00_infos/runbooks/debian13-install.md)

The guide is also attached separately and included as `INSTALL.md` inside the bundle. After transferring both files to the Debian user's home directory:

```bash
sha256sum -c watchme-0.1.0-rc.1-debian13-amd64.tar.gz.sha256
tar -xzf watchme-0.1.0-rc.1-debian13-amd64.tar.gz
cd watchme-0.1.0-rc.1-debian13-amd64
sudo bash watch_me/deployment/install-debian13.sh
```

**Prerequisites must already be installed:** Debian 13 amd64, CPython 3.13, `python3-venv`, iproute2, systemd and the existing Nginx. SSH transfer additionally needs an active SSH server. The bundle contains 34 Python wheels, not Debian OS packages; the installer never runs apt or downloads anything.

## Deployment Contract

- Application code: `/opt/watchme`; private persistent SQLite/key/config data: `/var/lib/watchme`.
- Dedicated unprivileged user and systemd service `watchme`; automatic boot and supervised poller.
- Backend binds only to `127.0.0.1:8787`, one worker, separate from ping.me.
- Nginx template serves `http://watchme.lan`, including WebSockets; permit loopback and `192.168.0.0/24`, deny other sources.
- Operator adds the separate virtual host and DNS A record `watchme.lan -> 192.168.0.100`; the installer does not change Nginx, DNS, firewall or ping.me.
- **Temporary unauthenticated, unencrypted HTTP LAN test explicitly selected by the user.** Every allowed client can modify inventory. Do not expose to the Internet or treat this as the final security configuration.
- Fresh-install only: existing installation/data/account/service paths are refused, not overwritten. Upgrades and private inventory migration are separate operations.
- Empty live inventory by default. No Mac database, SNMP communities, saved layout, mail configuration or private keys are bundled. Automatic email is disabled until separately configured on the new host.

## Verification

- 467 Python tests passed; 24 pre-existing FastAPI lifespan deprecation warnings.
- 80 JavaScript/frontend tests passed with existing local tooling, no downloads or LAN fixtures.
- 16 focused release tests cover wheel architecture/ABI/version checks, Linux target markers, dependency closure, unsupported extras, Python requirements, committed lock snapshots, secret-file rejection and checksums.
- Offline wheel closure verified for Linux x86_64 / CPython 3.13, including the explicitly approved `greenlet==3.3.2` SQLAlchemy dependency absent on the Mac ARM lock.
- Shell syntax and all embedded Python blocks compile; installer validates full manifest coverage, hashed pins and fresh-target preconditions before installation writes.
- All 95 bundle files verified against the internal manifest. No live `data/`, `.git` or `.venv` shipped.
- Extracted-source smoke test passed using the **existing Mac Python runtime**: fresh Alembic migrations to `0007`, empty live inventory, HTTP with Host `watchme.lan`, static assets, WebSocket, managed poller, restart, persisted MAC label, stopped-poller record and 0600 master key.
- Final bundle runtime files are byte-identical to the smoke-tested archive; only release commit/build metadata and its checksums differ.
- Scoped independent review identified five builder issues; all corrected and regression-tested before release construction.

**Not performed:** native Linux wheel execution, privileged installation, systemd hardening validation, Nginx configuration validation/reload or DNS/network checks on the Lenovo. These remain mandatory target-machine acceptance steps, followed by reboot/persistence and 48-72-hour observation before relying on it as the sole monitor.

## Build Identity

- Source commit: `3762e9625b82e79bfd0471d4ed61dec125dfa4e7`, branch `codex/seed-endpoint-layout` (not a merge to main).
- Bundle size: `51291612` bytes.
- Bundle SHA-256: `bfc8e23d6ae65ad1f87d4c6b2dd9277352660cd6a591e039698ce2e139523d7a`.
- Hashes detect corruption; this release has no independent signing key/signature.

Rebuild with the approved wheelhouse and the committed release builder. Actual release metadata is recorded in `RELEASE.json` in the archive. No services or settings on the Lenovo or Windows Mailpit were modified during preparation.

## Publication Verification

[Published prerelease v0.1.0-rc.1](https://github.com/sgm9p6bp4v-prog/watch.me/releases/tag/v0.1.0-rc.1): GitHub API confirms `draft=false`, `prerelease=true`, three assets and a lightweight tag pointing exactly to `3762e9625b82e79bfd0471d4ed61dec125dfa4e7`. The uploaded archive size and GitHub asset SHA-256 digest match the local bundle above. Verified after publication, not inferred from a successful Git push.
