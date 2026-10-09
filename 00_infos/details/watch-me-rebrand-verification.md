# watch.me Rename Verification

Date: 2026-10-03

The user authorized renaming the application and the GitHub repository to
`watch.me`. Python identifiers use `watch_me` and `WatchMeState`.

## Scope

- UI title, API title/service, poller output and SMC user-agent
- Python package/imports, launcher and backup scripts, documentation and assets
- Canonical database, credential key, state snapshot and backup filenames
- Browser preferences migrated without invalidating saved topology positions
- Generated context adapters mechanically synchronized from canonical context

Legacy names remain only in compatibility inputs and their regression tests:
existing database/state/key filenames, environment variables, backup formats
and browser storage keys. Historical backup archive contents are not rewritten.
The workspace directory itself is not moved, to preserve the desktop project's
configured path. No dependency was installed or downloaded.

## Data Safety

Stopped API and poller before renaming local files. Created a consistent SQLite
backup and copied the existing credential key and JSON snapshot to
`data/backups/watch.me-pre-rebrand-20261003/` (Git-ignored).

Compared the backup to the live renamed application:

- 77 device IDs unchanged; all saved layouts unchanged
- 13 seeds and 13 decrypted credential records preserved
- 92 links and 11,483 stored interface samples preserved at migration
- `/api/health` returned HTTP 200, service `watch.me`, storage `database`
- `/openapi.json` and the HTML page both use `watch.me`
- Updated JavaScript is served by `/assets/app.js`

## GitHub

Repository ID `1258737842` is unchanged. Verified new full name:
`sgm9p6bp4v-prog/watch.me`. Local `origin` points to
`https://github.com/sgm9p6bp4v-prog/watch.me.git`.

## Verification Commands

```bash
.venv/bin/python -m pytest -q tests 87_tests
node --test tests/test_presentation_scroll.mjs 87_tests/test_topology_cleanup.mjs 87_tests/test_branding_preferences.mjs
node --check web/app.js
git diff --check
curl -sf http://127.0.0.1:5173/api/health
```

The existing bundled Node executable was used; no package installation is needed.
