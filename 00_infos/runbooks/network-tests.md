# Real Network Tests

## Scope

- The default origin is the Mac running watch.me. The actual route-selected IPv4 address is bound explicitly in iperf3.
- The optional QLab B origin runs iperf3 on QLab B (192.168.0.8), only against the QNAP TS-431X2 (192.168.0.241:5201). See the [QLab B setup](qlab-b-speed-test.md).
- Destination is an explicitly selected RFC1918 IPv4 address running a compatible iperf3 server. SSH, SNMP and an imported seed alone do not provide that server.
- The existing iperf3 binary on the selected origin is used. No installation or download is performed by watch.me.
- Loading the page, reading history or viewing the map never starts a traffic test.

## Operation

On QLab B, start the already installed tool with `iperf3 -s -p 5201`. The confirmed target address is `192.168.0.8`; verify that the intended network interface is configured and reachable. An open ICMP/ping path is not proof that the iperf3 server is listening.

On this Mac, start watch.me using `./scripts/run_watch.me.sh` from a normal macOS Terminal and leave that Terminal open. On 2026-11-10, the same client command succeeded directly but returned `No route to host` when launched by the detached coding-session backend. Restarting the backend from Terminal made the app's one-second remote TCP test succeed. Do not replace this working Terminal-owned process with a detached coding-tool process without revalidating LAN access. No firewall or privacy settings were changed. See [Apple's local-network privacy guidance](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy) for execution-context differences; the precise OS denial mechanism was not logged.

Open Dashboard -> Speed test. Start test explicitly launches an asynchronous client. Stop test terminates and reaps that client. Closing the overlay makes a best-effort cancellation request; the backend watchdog still bounds the lifetime if the browser disappears before a cancellation is delivered. Reopening reconnects to an active run, if any.

For QLab B, Stop closes the SSH input channel to signal the restricted runner. If the SSH connection is already broken, the independent runner watchdog bounds the remaining execution time. A configured profile is not a claim that SSH is currently reachable or authenticated.

Defaults: TCP, send, 10 seconds, target rate 50 Mbit/s, port 5201. The rate is a pacing target, not proof of link capacity and not an exact instantaneous bandwidth ceiling. There is one active test at a time. Duration is capped at 30 seconds, single-direction target rate at 200 Mbit/s, bidirectional target rate at 100 Mbit/s per direction (200 Mbit/s combined). Payload overhead and unrelated network traffic are additional.

Connect timeout is 3 seconds. Receive/bidirectional tests additionally use a 5-second receive-idle timeout. All modes have a duration-plus-12-second watchdog and a bounded terminate/kill fallback. The production API rejects local/self destinations, public addresses, multicast, potential `.0`/`.255` broadcasts, and broadcasts derived from the Mac's configured subnets. Loopback is enabled only in isolated tests, never through the application API.

The standard launch script bounds Uvicorn's request/WebSocket shutdown wait to 15 seconds before application cleanup. This avoids indefinitely waiting on an idle event-stream handler when restarting the local server.

## Data Integrity

- Per-second chart samples come from iperf3 JSON streaming, with explicit sender/receiver roles. Chart buckets show measured interval peaks, not generated data.
- Summary throughput/bytes use the receiver's reported summary, independently from sender intervals. Missing measurements remain `n/a`; failed, cancelled and interrupted tests are not completed results.
- Bidirectional results are stored separately under `directions.send` and `directions.receive`. A Send/Receive result selector changes the chart and metrics; history lists both independently, and JSON export retains both.
- Real results are stored in `network_test_runs` in the existing SQLite database, separately from inventory snapshots. Last 100 records are retained; history displays the latest 20. Raw final JSON is retained when available.
- Service startup marks unfinished records interrupted; it never resumes or repeats a traffic test. A host file lock prevents competing service owners for the same database. Database errors fail closed before a new client can launch.
- Existing online database backup includes network-test history. Migration `0006_network_tests` is additive; its downgrade drops only network-test history.

## Map Evidence

**Current selection** shows a read-only topology estimate. **Test result** shows the topology region and SNMP evidence saved with that run, even if the form selection or layout subsequently changes.

For local-origin tests, watch.me looks for exact endpoint IP/MAC matches. If the destination has no IP in inventory, an existing interface-scoped IPv4 neighbor cache entry can match its MAC; no probe is sent to populate the cache. When just one endpoint is known, only its known active switch attachments can be evaluated, never a complete path.

The collector reads only the candidate interfaces, with at most four configured switches and 24 ports. It uses read-only SNMP GETs for 64-bit RX/TX octets, counter discontinuity and uptime before, during and after the test. Background and test windows are separate. The received bytes reported by iperf3 are compared against the expected direction on each port. Missing, reset, noisy or misaligned samples cannot prove a path. Unreachable switches do not stop the throughput measurement. Opening the map does not start SNMP collection.

- **Green, coherent:** one end-to-end candidate is supported on all required ports, including both sides of trunks, and measured alternatives are contradicted.
- **Yellow, partial:** the topology or the measured port coverage is incomplete.
- **Red, ambiguous:** several candidates remain plausible, or the readings contradict every candidate. In the latter case no route is drawn as plausible.
- **Neutral:** usable measurements or a recorded graph are unavailable. Dashed segments in colored routes are not supported by the comparison.

Very short or low-rate tests may only produce partial evidence, especially when background traffic is high or the device refreshes counters slowly. This is aggregate traffic correlation, not a packet trace.

LLDP/FDB observations do not prove per-packet forwarding. VLAN membership, STP forwarding, LAG member selection and routed next hops may change the real route. Stale/down/management-only edges and endpoint transit are excluded. Multiple candidate paths, weak observations and missing identities are displayed explicitly. No match means no guessed attachment.

Official tool reference: [ESnet iperf3 manual](https://software.es.net/iperf/invoking.html).

## Verification

From repo root, with existing dependencies only:

```sh
.venv/bin/python -m pytest tests 87_tests -q
WATCH_ME_BROWSER_PROOF_DIR=/private/tmp/watch-me-real-speed-proof node --test tests/*.mjs 87_tests/*.mjs
curl -sf http://127.0.0.1:5173/api/network-tests/config
```

The Python suite includes six one-second 1-Mbit/s runs using an isolated temporary database and a one-off server bound only to `127.0.0.1`. It requires permission for local sockets, not LAN access. Browser fixtures intercept every speed-test API call and generate no real network load.

Remote QLab B throughput acceptance requires a fresh explicit Start action while the intended LAN and its iperf3 server are available. Do not interpret loopback or fixture results as LAN throughput measurements.
