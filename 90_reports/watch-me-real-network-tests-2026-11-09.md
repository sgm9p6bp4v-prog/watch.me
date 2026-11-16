# Real Network Test Verification

Historical report. The feature was retired on 2026-11-16; the UI, API and runner are no longer part of watch.me.

Date: 2026-11-09. Scope: bounded local-origin iperf3 execution, real-data UI and explicitly inferred topology candidates. Implementation checkpoint `87f1fed`; independent-review fixes `ff723fb`.

## Implemented

- User-confirmed origin is the Mac running watch.me. Actual route-selected local IPv4 is bound to the iperf3 client. No arbitrary remote-origin control or remote agent was installed.
- Real TCP/UDP send, receive and bidirectional tests use the existing iperf3 binary and JSON streaming. Start is explicit, Stop terminates/reaps the client, cancellation and deadline failures remain terminal non-success results.
- One test at a time, 1-30 seconds, 1-200 Mbit/s configured target rate, and at most 100 Mbit/s per direction for bidirectional tests. The target rate is pacing, not measured maximum link capacity or an exact instantaneous ceiling.
- Sender intervals, receiver summaries and both bidirectional result streams are distinct. Missing values stay unavailable; no simulation or old hard-coded measurement is presented as a new result.
- Last 100 records persist in the existing SQLite database, independently from monitoring inventory. Incomplete records become interrupted after restart, without replaying traffic. The history UI lists 20 results; JSON download retains the real result and final raw output when available.
- Read-only map copy preserves saved coordinates and highlights only explicitly labelled topology candidates. No packet animation or certified forwarding-path claim. Missing identities, stale/weak evidence, management-only links, endpoint transit, alternate paths and VLAN/STP/LAG uncertainty are handled explicitly.

## Review And Regression

- Python suite: **658 passed**. Existing FastAPI startup/shutdown-hook deprecation warnings remain; no failures.
- JavaScript suite: **105 passed**, zero skipped, including browser fixtures at desktop and narrow mobile widths.
- Six real iperf3 checks ran only on `127.0.0.1`, at 1 Mbit/s for one second: TCP/UDP send, receive and both. Temporary databases and one-off loopback servers were cleaned up. These are not LAN throughput results.
- UI fixtures verified explicit Start/Stop API calls, unknown versus measured zero, both directional summaries, duplicate-name target identity, late cancellation ownership, failed history refresh, retryable initialization and best-effort cancellation on overlay close.
- Independent read-only backend/frontend reviews found four P2 issues. Loopback-peer validation, pending cancellation ownership, exact selected-IP retention and separate Send/Receive result views were fixed with regressions. Follow-up reviews reported no remaining P1/P2 within their scoped diffs.
- Source compile and diff whitespace checks passed. Standard launch-script shell syntax and the new 15-second Uvicorn graceful-shutdown flag passed focused startup tests.

Browser evidence is local under `/private/tmp/watch-me-real-speed-reviewed`, `/private/tmp/watch-me-real-speed-final-proof` and `/private/tmp/watch-me-real-speed-live.png`; fixture values are not operational measurements.

## Runtime And Preservation

- Online backup before activation: `data/backups/watch.me-backup-20261109T120048Z-0480302a.tar.gz`. It contains the database and master key; protect it as a secret. The archive is not encrypted and is not committed.
- Old API waited indefinitely for idle event-stream tasks to finish. Its identity was checked before a second Uvicorn interrupt completed shutdown. No replacement was started concurrently. The replacement and standard launcher now use a 15-second request/WebSocket shutdown bound.
- Additive migration `0004_encrypt_seed_credentials -> 0005_sample_provenance -> 0006_network_tests` completed. Existing provenance tables were preserved; no inventory tables were rebuilt.
- API PID at activation: `1357`, listening only on `127.0.0.1:5173`. Health HTTP 200, polling alive, real iperf3 capability available (`iperf 3.21`). New operational test history remained empty: **zero LAN tests started**.
- Before/after comparisons preserved 79 device IDs and saved coordinate records, 12 encrypted credential records, 32 MAC labels, 6 device labels and all port-alert policies. Master key matches the backup checksum. SQLite quick check returned `ok`.
- Live Chrome smoke opened/closed the real dashboard overlay, loaded capabilities and real inventory, rendered 79 map nodes, retained the 40px frame and showed no measured values without a test. No browser errors or API writes occurred in the final read-only smoke.
- An earlier fresh-browser smoke attempted the existing app's one-time topology-layout migration. That POST was intercepted and never executed. The final smoke used the established layout-version preference and made no writes.

## Current Limits And Remaining Acceptance

- The currently selected route toward `192.168.0.8` uses **en0, 10.10.17.62**. Source selection and local-IP/broadcast exclusions were verified without sending a payload. This is not the old hard-coded Ethernet origin. Verify that this is the intended network before starting a real remote test.
- Saved inventory identifies QLAB B by MAC `9c:76:0e:7c:ef:f6`, but its stored IP remains unknown. Neither that target IP nor the currently selected Mac source has an exact current topology match. The live map correctly reports Path unknown, rather than guessing endpoint attachments.
- Remote QLab B server readiness, cross-version remote interoperability and end-to-end LAN throughput have not been tested in this change. They require the intended LAN, an explicitly started iperf3 server on QLab B, and a fresh explicit Start action. The local/fixture tests are not a substitute.
- The screenshot with red crosses was not received. Requested exact graphical removals remain pending that input; no crossed-out fields were guessed. Existing controls were retained except that the source is now correctly fixed to this Mac.
- This work does not close the existing FDB consistency HOLD, certify all physical topology links, or establish that the app is a sole production monitor.

Historical tool reference: [ESnet iperf3 manual](https://software.es.net/iperf/invoking.html).
