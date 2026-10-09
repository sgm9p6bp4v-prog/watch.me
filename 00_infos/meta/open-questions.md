# Open Questions

## Active

- [HOLD-WATCH-ME-INVENTORY-165] **OPEN** | Full SNMP inventory of `.165` sometimes times out. Date: 2026-10-09.
  - Scope: normal metrics polling recovers and has succeeded with 14/14 sources; full inventory has failed twice for this source during verification.
  - Next step: isolate the failing SNMP table and compare bounded GET/GETBULK reads; do not increase deadlines or claim a successful inventory without evidence.
  - verify_command: inspect `/api/poll-runs` after a normal full inventory and check `.165` plus `topology_collection` / `metrics_collection` in `/api/snapshot`.
  - Evidence: `90_reports/watch-me-reliability-verification-2026-10-09.md`.
  - Not a blocker for the tested code-only fixes; remains an operational diagnostic, not RESOLVED.

## Explicitly Deferred

- LAN exposure and authentication: user requested access only from this Mac.
- External notifications: user requested in-app alarms only.
- Disruptive live failure/reboot tests, long-term soak test and full physical topology validation: not performed on the operational LAN.
