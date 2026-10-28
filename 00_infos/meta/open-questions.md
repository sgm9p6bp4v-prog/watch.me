# Open Questions

## Active

- [HOLD-WATCH-ME-FDB-165] **OPEN** | `.165` responds but FDB port/status rows are not consistent in the app collector. Date: 2026-10-28.
  - Scope: two complete collector calls finished in 3.58/3.53 seconds with 31/31 metric interfaces and complete LLDP, but `q_bridge: inconsistent FDB port/status rows` kept topology partial.
  - Next step: compare per-index Q-BRIDGE port/status observations and collection timing; distinguish dynamic-table churn from firmware output. Do not declare the topology complete or suppress the guard without evidence.
  - verify_command: inspect `.165` `topology_collection` in `/api/snapshot` after an inventory; compare bounded read-only `watch_me.diagnostics.snmp_inventory` results.
  - Evidence: `90_reports/watch-me-mvp-validation-2026-10-28.md`.

## Resolved

- [HOLD-WATCH-ME-INVENTORY-165] **RESOLVED 2026-10-28** | Previous `.165` SNMP transport/full-inventory timeout.
  - Resolution: user repaired the physical fault; no collector timeout was increased to mask it.
  - Verified-Via: 47/47 inventory OIDs completed twice; metrics GET/GETBULK 12/12 each; two app collector calls completed in 3.58/3.53 seconds, 31/31 metric interfaces, no timeout.
  - verify_command: `.venv/bin/python -m watch_me.diagnostics.snmp_inventory --host 192.168.100.165 --mode inventory --deadline 120`.
  - Evidence: `90_reports/watch-me-mvp-validation-2026-10-28.md`.
  - Limit: this closes the old timeout only. Remaining FDB consistency is tracked separately above; long-term reachability is not certified by short probes.

## Explicitly Deferred

- LAN exposure and authentication: user requested access only from this Mac.
- External notifications: user requested in-app alarms only.
- Disruptive live failure/reboot tests, long-term soak test and full physical topology validation: not performed on the operational LAN.
