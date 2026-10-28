# watch.me: Local MVP Validation

Date: 2026-10-28. Branch: `codex/seed-endpoint-layout`.
Resumed from `c52fcbe`; interrupted code preserved in checkpoint `fafa265`.

## Scope And Decisions

- One Mac only, bind `127.0.0.1:5173`; in-app alarms only.
- Persistent per-interface alert selection, not per-interface polling disablement.
- All operational choices retained; no real ports automatically muted.
- No installations/downloads, switch writes, cable changes or network stress tests.
- The old permission to interrupt the BGS trunk was time-specific and not reused.
- Physical failure tests and 48-72-hour observation remain future acceptance work.

## Port Alert Selection

The Monitor carousel and grid expose `Port alerts` for managed SNMP interfaces.
Effective choices are persisted under stable device/interface IDs in the existing
SQLite-backed settings. No new dependency or destructive schema migration.

Excluding an interface preserves SNMP status, traffic, history and host loss
alerts. Existing port incidents are retained with `suppressed: true` and quality
`excluded`, not marked as recovered. Re-enabling requires valid current data
before automatic resolution; stale/missing data cannot claim recovery.

The API validates booleans strictly, rejects unknown/cross-device interfaces,
and commits the policy, incident state and event atomically. Rediscovery and
restart do not silently remove overrides. `Clear All` resets overrides together
with the inventory. Browser refresh and competing action responses cannot
silently overwrite a pending choice; failures remain visible and retryable.

## .165 Read-Only Evidence

User reports that the physical fault was repaired. No SNMP timeout was reproduced
in the following bounded probes with the existing saved credentials:

- Sequential inventory diagnostics: 47/47 OIDs completed twice.
- Metric GETBULK and GET: 12/12 OIDs each; 31 rows per interface OID, one uptime row.
- Q-FDB port/status: 53 rows in each diagnostic table; ARP: six rows each.
- Standard LLDP returned no rows; the FS private LLDP profile returned data.
- No errors, deadline expiry or row truncation in those diagnostic probes.
- Two additional calls to the actual `discover_seed()` collector completed in
  3.58 and 3.53 seconds, each with 31/31 metric interfaces and complete LLDP.

The actual collector marked FDB consistency partial in both calls:
`q_bridge: inconsistent FDB port/status rows`. That is a distinct remaining
topology issue, not a transport timeout. All table reads completing does not
prove the two dynamic tables form a consistent snapshot. Existing partial-data
guards remain active; no inferred link was promoted just to make the result green.

Reproduce table probes using already installed Python, without printing secrets:

```bash
.venv/bin/python -m watch_me.diagnostics.snmp_inventory --host 192.168.100.165 --mode inventory --deadline 120
.venv/bin/python -m watch_me.diagnostics.snmp_inventory --host 192.168.100.165 --mode metrics --deadline 60
.venv/bin/python -m watch_me.diagnostics.snmp_inventory --host 192.168.100.165 --mode get --deadline 60
```

The diagnostic loader opens SQLite read-only and requires an existing key;
it neither constructs operational state nor creates credentials/files. Results
contain source IP, OID, timing, row counts and redacted error categories, not
community strings, keys or raw row values. Bounds and cancellation are tested.
Live collector defaults are unchanged; no timeout was increased to mask a fault.

## Verification

Python regression run: **432 passed**, including 29 port-policy/API/fault cases
and 82 diagnostic cases. Existing FastAPI `on_event` deprecation warnings remain;
they were not expanded into an unrelated lifecycle refactor.

```bash
.venv/bin/python -m pytest tests 87_tests -q
.venv/bin/python -m compileall -q watch_me
git diff --check
```

JavaScript/browser final run: **85 passed, zero skipped**. Browser tests use
isolated fixture inventory; they do not mute a live port. The first new browser
test caught an assertion against a removed legacy page; it was corrected to
verify the actual dashboard. Carousel/grid identity, focus, pending saves,
failure/retry, exclusion counts and desktop/mobile controls were then verified.
Fixture screenshots: `/private/tmp/watch-me-mvp-proof/port-alerts-*.png`.

```bash
WATCH_ME_BROWSER_PROOF_DIR=/private/tmp/watch-me-mvp-proof \
  /Users/francescos-dienstrechner/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node \
  --test tests/*.mjs 87_tests/*.mjs
```

Pre-activation backup:
`data/backups/watch.me-backup-20261028T101526Z-hc_m_gxs.tar.gz`.
The baseline contained 74 devices, 12 SNMP seeds and two SMC hosts, no port
overrides and no retained interface-history rows. Previously allocated SQLite
file size is not proof of retained samples. This backup contains the key and
must be protected; it is not an encrypted archive.

## Operational Limits

The server and automatic poller were started on the existing port. Early cycles
had 10 of 14 configured sources responding; `.155`, `.160` and SMC hosts
`.104`/`.156` initially did not respond. These failures were not silently excluded.
A later cycle finished at 10:45:16 UTC with 14 successes / zero failures; collection
was still partial, which is not the same as a source timeout. `.165` metrics
responded with complete measurements while FDB remained partial.

Preservation check: all 14 managed device IDs retained, all SNMP interface IDs
retained, all 74 saved coordinate pairs unchanged, MAC/device labels unchanged,
and the 12 encrypted credential records unchanged. Each SMC source reported
five adapters instead of the six in the old stored inventory; the remaining
adapter IDs are stable and the source-reported change was not overwritten.
Live port choices changed through the UI during verification and were preserved,
not reset to the initially empty override dictionary. DB integrity_check: `ok`.

Final restart verified: API PID 72950, automatically managed poller PID 72955,
listening only on `127.0.0.1:5173`. The script compared port choices immediately
before and after restart: unchanged. Further UI changes were left intact.
Three subsequent metric cycles finished at 11:33:23, 11:33:53 and 11:34:25 UTC:
14 successes / zero failures, durations 9.10/8.74/8.94 seconds, roughly 30-second
cadence. At 11:34:34 UTC the API answered in 0.58 seconds; `.165` was up with
31 interfaces and complete metrics; topology was still partial. There were 337
interfaces with a current input rate and 37,696 retained interface samples.
These are point-in-time observations, not a promise of uninterrupted monitoring.

The old API shutdown canceled two outstanding tasks after its 15-second graceful
timeout, then completed and stopped its poller. The new worker started normally;
no preference loss was observed. This local restart is not a switch reboot or
a clean-machine recovery test.

Independent read-only review of `cf530e6..3ba6055` found no actionable P1/P2
within the reviewed MVP changes. The reviewer did not independently repeat
browser/restart tests; those were run by the implementing session. This is not
a claim that every part of the app has no remaining defects.

Scoped MVP work is complete. The manifest's earlier `watch-me-rebrand` reference
was restored without declaring that separate earlier sprint complete. Commits
remain local; no GitHub push was performed in this phase.

No physical outage/reboot test, multi-day soak test, off-Mac recovery, new
installation, external alert delivery or OS-level server autostart is claimed.
The practical next steps and acceptance criteria are in
`00_infos/runbooks/mvp-acceptance.md`. Loopback-only access and in-app alarms
remain the user's chosen perimeter, not unattended production certification.
