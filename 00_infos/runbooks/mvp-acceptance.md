# Local MVP Acceptance

Scope: one Mac, existing imported SNMP seeds and SMC hosts, in-app alarms only.
The following criteria are a project acceptance proposal, not an external
certification. A passing software regression is not a passing physical test.

## Data And Alert Rules

- Successful ICMP ping does not prove SNMP collection or valid traffic rates.
- A failed source becomes unknown initially and down after three consecutive
  failed observations. Unknown/stale measurements must never become measured zero.
- A reachable source recovers on a valid observation; traffic requires a new
  counter baseline and a second compatible sample before a rate can be trusted.
- Port alerts can be excluded explicitly without stopping data collection.
  Existing incidents remain excluded, not falsely resolved. Host loss remains an alarm.
- Confirmed, pending, inferred and shared-port topology/traffic remain distinct.

## Isolated Regression Checks

From the repository root, using existing tools only:

```bash
.venv/bin/python -m pytest tests 87_tests -q
.venv/bin/python -m compileall -q watch_me
git diff --check
```

`87_tests/test_port_alert_policy.py` covers port exclusions, restart persistence,
API validation, unknown/down/recovery, history continuity and failed-write rollback.
Existing poller tests cover bounded deadlines, concurrent edits and worker recovery.
Browser fixtures use fake inventory and never mute a real operational port.

## Non-Disruptive Live Checks

1. Back up the live DB/key and record managed IDs, port IDs, labels and coordinates.
2. Start `scripts/run_watch.me.sh`; verify loopback bind and `/api/health`.
3. Observe completed `/api/poll-runs`, not only a worker heartbeat or WebSocket.
4. Probe `.165` with saved credentials and finite SNMP GET/GETBULK deadlines.
   Repeat and report row completeness as well as transport success.
5. Verify automatic metric cycles and at least one complete inventory of the
   source. Partial or unsupported tables remain explicitly reported.
6. Compare preserved inventory and settings after a server restart.

Record commands, timestamps, outcomes and deviations in a dated report under
`90_reports/`. Never include community strings, passwords or decrypted records.

## Physical Failure Test: Not Yet Run

Obtain a fresh maintenance window and the operator's approval for the exact
switch/port before each physical test. The 2026-10-09 permission to disconnect
`.165` port 28 was time-specific and does not authorize a later interruption.
That port was a trunk toward Sternpunkt, so an endpoint port is preferable.

1. Identify the physical peer from switch configuration and current evidence.
2. Record a healthy baseline and the current polling interval.
3. Operator disconnects the approved cable; record the exact time.
4. Verify port-down at the reachable peer, unknown/down at an isolated source,
   cleared stale traffic and preserved pre-existing incidents. Measure latency.
5. Operator reconnects; record time, valid recovery and traffic-baseline rebuild.
6. Confirm no duplicate devices, altered labels or unintended map displacement.

SNMP denial while ping works, switch reboot, and API/poller failure are separate
cases. Do not combine them into one outage or reconfigure network ACLs without
specific approval. Tests on fake data do not satisfy these physical cases.

## Continuous Observation: Not Yet Run

Proposed initial window: 48-72 uninterrupted hours with the Mac awake and the
LAN connected. The app must remain running independently of an open browser.
Record sample age, source failures, cycle durations, memory/DB growth and false
alarms; inspect every unexplained gap. Completed short probes are not a soak test.

Raw traffic history currently defaults to one hour. Export an appropriate
redacted health log during the window or explicitly agree a retention change;
do not assume the UI can reconstruct two days of traffic after the fact.

For unattended use as the sole monitor, additionally agree independent failure
notification, OS-level server supervision, off-Mac backups and a clean-machine
installation/restore test. These are not silently enabled by this MVP work.
