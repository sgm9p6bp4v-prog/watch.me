# Monitor Search And Stable Refresh

Verified on 2026-10-07.

## Scope

- Add a magnifying-glass button immediately before the carousel/grid toggle.
- Filter both views by name, IP, MAC, vendor, model or description.
- Keep card identity, selected device, internal scroll, focused input and unsaved labels across snapshot refreshes.
- Continue live snapshot refreshes and polling at the existing intervals.
- Reserve space for the controls at narrower desktop widths.

## Verification

- `node --test 87_tests/*.mjs`: 30 passed, 0 failed, including 9 focused search/refresh regressions.
- `node --check web/app.js`: passed.
- `git diff --check -- web/app.js web/index.html web/styles.css`: passed.
- `curl -sf http://127.0.0.1:5173/api/health`: status `ok`, service `watch.me`, storage `database`.
- Browser search: `QLab` found 5/74 devices; `192.168.100.103` found Rack201; `9c760e7ceff6` found QLAB B.
- No-match state, clear, Escape, grid/carousel toggling and opening the filtered device history passed.
- QLAB B retained a temporary description draft, input focus and internal scroll position 415 across multiple automatic refreshes. The draft was removed without saving.
- At 390px viewport width, the search panel occupied x=46..366 without horizontal overflow. Viewport override was reset afterward.
- No browser console errors were observed.

No dependencies were installed and no inventory records or labels were changed.
