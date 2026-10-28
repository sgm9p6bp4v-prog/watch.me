import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const source = readFileSync(new URL("../web/app.js", import.meta.url), "utf8");
const css = readFileSync(new URL("../web/styles.css", import.meta.url), "utf8");
const definitions = source.slice(source.indexOf("const TOPOLOGY_LAYOUT_VERSION"), source.lastIndexOf("\nselectPatternBreakImage();"));
const copy = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let index = 0; index < 20; index++) await Promise.resolve(); };

function fixture() {
  return {
    devices: [{
      id: "rack-01", name: "Fixture rack", device_type: "switch", status: "up", seed_key: "fixture", alerting_enabled: true,
      interfaces: Array.from({ length: 8 }, (_, index) => ({
        id: `port-${index}`, name: `GigabitEthernet0/${index + 1}`, if_alias: "Fixture only", oper_status: "down", admin_status: "up",
        ...(index === 1 ? { alerting_enabled: false, alerting_configured: true } : {})
      }))
    }, {
      id: "endpoint-test", name: "Fixture endpoint", device_type: "endpoint", status: "observed", asset_mac: "02:00:00:00:00:01",
      interfaces: [{ id: "nic", name: "NIC" }]
    }],
    alerts: [
      { id: "active", device_id: "rack-01", interface_id: "port-0", title: "Port fault", detail: "Fixture fault", state: "active" },
      { id: "muted", device_id: "rack-01", interface_id: "port-1", title: "Excluded fault", detail: "Retained evidence", state: "acknowledged",
        suppressed: true, suppression_reason: "Port alerts disabled", quality: "excluded" }
    ],
    events: [], links: [], seeds: [], metric_catalog: [], runtime: {}, device_labels: {},
    settings: { polling: {}, security: {} },
    operational_summary: { poll_health: { status: "ok" }, latest_data: { status: "fresh" }, problems: [] }
  };
}

function savedSnapshot(base, port, enabled) {
  const snapshot = copy(base);
  const iface = snapshot.devices[0].interfaces.find((item) => item.id === port);
  iface.alerting_enabled = enabled;
  iface.alerting_configured = true;
  snapshot.alerts = snapshot.alerts.map((alert) => alert.interface_id !== port ? alert : {
    ...alert, suppressed: !enabled, suppression_reason: enabled ? "" : "Port alerts disabled", quality: enabled ? "ok" : "excluded"
  });
  return snapshot;
}

function harness() {
  let timerId = 0;
  const timers = new Map();
  const requests = [];
  const elements = new Map(["backendState", "alertList", "dashboardOpsGrid", "kpiGrid"].map((id) => [id, {
    innerHTML: "", textContent: "", querySelectorAll: () => []
  }]));
  const context = vm.createContext({
    AbortController,
    window: {
      matchMedia: () => ({ matches: false }),
      localStorage: { getItem: () => null },
      location: { hash: "" },
      setTimeout: (fn, delay) => { const id = timerId++; timers.set(id, { fn, delay }); return id; },
      clearTimeout: (id) => timers.delete(id)
    },
    document: { getElementById: (id) => elements.get(id) || null, querySelector: () => null },
    PresentationScroll: class {},
    fetch: (path, options) => new Promise((resolve, reject) => requests.push({ path, options, resolve, reject }))
  });
  vm.runInContext(definitions, context);
  vm.runInContext("renderPresentationDevices = () => {}; renderAll = () => {};", context);
  const state = vm.runInContext("appState", context);
  state.snapshot = fixture();
  state.initialViewReady = true;
  const reply = (index, payload, status = 200) => requests[index].resolve({ ok: status < 400, status, json: async () => payload });
  const fireRefresh = () => {
    const entry = [...timers.entries()].find(([, timer]) => timer.delay === 0);
    assert.ok(entry, "A follow-up snapshot must be scheduled");
    timers.delete(entry[0]);
    entry[1].fn();
  };
  return { context, state, requests, timers, elements, reply, fireRefresh };
}

test("port controls match managed-seed eligibility and effective default-on interface policy", () => {
  const h = harness();
  const device = h.state.snapshot.devices[0];
  assert.equal(h.context.canConfigureInterfaceAlerting(device), true);
  for (const override of [
    { seed_key: "" }, { alerting_enabled: false }, { alerting_enabled: undefined }, { smc_source_key: "smc" },
    { device_type: "endpoint" }, { device_type: "segment" }, { device_type: "media-server" }, { id: "candidate-0123" }
  ]) {
    const excluded = { ...device, ...override };
    assert.equal(h.context.canConfigureInterfaceAlerting(excluded), false, JSON.stringify(override));
    assert.equal(h.context.renderInterfaceAlertingControl(excluded, device.interfaces[0]), "");
  }
  assert.equal(h.context.canConfigureInterfaceAlerting(null), false);
  assert.equal(h.context.renderInterfaceAlertingControl(device, {}), "");
  for (const iface of [{ id: "a" }, { id: "a", alerting_enabled: true }, { id: "a", alerting_configured: false }]) {
    assert.equal(h.context.interfaceAlertingState(device, iface).enabled, true);
  }
  assert.equal(h.context.interfaceAlertingState(device, { id: "a", alerting_enabled: false }).enabled, false);
  assert.match(h.context.renderInterfaceAlertingSummary(device), /7 \/ 8 enabled \/ 1 excluded/);
  assert.match(h.context.renderInterfaceAlertingControl(device, device.interfaces[1]), /Port alerts excluded/);
  assert.notEqual(h.context.interfaceAlertingKey("a/b", "c"), h.context.interfaceAlertingKey("a", "b/c"));
});

test("invalid targets and non-boolean values never submit writes", async () => {
  const h = harness();
  for (const args of [["unknown", "port-0", false], ["rack-01", "missing", false], ["endpoint-test", "nic", false], ["rack-01", "port-0", 0]]) {
    await h.context.saveInterfaceAlerting(...args);
  }
  assert.equal(h.requests.length, 0);
});

test("successful save retains snapshot truth in flight and only writes the chosen port", async () => {
  const h = harness();
  const original = copy(h.state.snapshot);
  const pending = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  assert.equal(h.requests[0].path, "/api/interface-alerting");
  assert.equal(h.requests[0].options.method, "POST");
  assert.deepEqual(JSON.parse(h.requests[0].options.body), { device_id: "rack-01", interface_id: "port-0", enabled: false });
  assert.deepEqual(copy(h.state.snapshot), original);
  const device = h.state.snapshot.devices[0];
  const html = h.context.renderInterfaceAlertingControl(device, device.interfaces[0]);
  assert.match(html, /aria-disabled="true"/);
  assert.doesNotMatch(html, /\sdisabled(?:[\s>])/);
  assert.match(html, /Saving\.\.\./);
  await h.context.saveInterfaceAlerting("rack-01", "port-0", true);
  assert.equal(h.requests.length, 1, "A pending checkbox must not write twice");
  const snapshot = savedSnapshot(original, "port-0", false);
  h.reply(0, { snapshot, interface_alerting: { enabled: false } });
  await pending;
  assert.deepEqual(copy(h.state.snapshot), snapshot);
  assert.equal(h.state.interfaceAlertingEdits.size, 0);
  assert.equal(h.state.snapshot.alerts[0].state, "active", "Exclusion must not become resolution");
});

test("refresh requested during a pending save waits, coalesces and refetches afterward", async () => {
  const h = harness();
  const pending = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  await Promise.all([h.context.loadSnapshot(), h.context.loadSnapshot()]);
  assert.equal(h.requests.length, 1);
  assert.equal(h.state.snapshotRefreshPending, true);
  const snapshot = savedSnapshot(h.state.snapshot, "port-0", false);
  h.reply(0, { snapshot });
  await pending;
  h.fireRefresh();
  assert.equal(h.requests.length, 2);
  h.reply(1, snapshot);
  await h.state.snapshotRequest;
  assert.equal(h.state.snapshotRefreshPending, false);
  assert.equal(h.state.snapshotWritesPending, 0);
});

test("GET started before a save cannot undo it even when the GET finishes first", async () => {
  const h = harness();
  const stale = copy(h.state.snapshot);
  const get = h.context.loadSnapshot();
  const save = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  h.reply(0, stale);
  await get;
  assert.equal(h.state.snapshot.devices[0].interfaces[0].alerting_enabled, undefined);
  assert.equal(h.context.interfaceAlertingState(h.state.snapshot.devices[0], h.state.snapshot.devices[0].interfaces[0]).enabled, false);
  const snapshot = savedSnapshot(stale, "port-0", false);
  h.reply(1, { snapshot });
  await save;
  h.fireRefresh();
  h.reply(2, snapshot);
  await h.state.snapshotRequest;
  assert.equal(h.state.snapshot.devices[0].interfaces[0].alerting_enabled, false);
});

test("failed save rolls back to current truth, exposes error and permits retry", async () => {
  const h = harness();
  const pending = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  h.reply(0, { detail: "Fixture save refused" }, 503);
  await pending;
  const device = h.state.snapshot.devices[0];
  assert.deepEqual(copy(h.context.interfaceAlertingState(device, device.interfaces[0])), {
    enabled: true, pending: false, syncing: false, error: "Fixture save refused"
  });
  assert.match(h.context.renderInterfaceAlertingControl(device, device.interfaces[0]), /Save failed/);
  assert.equal(h.state.snapshot.alerts[0].state, "active");
  const retry = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  h.reply(1, { snapshot: savedSnapshot(h.state.snapshot, "port-0", false) });
  await retry;
  assert.equal(h.state.interfaceAlertingEdits.size, 0);
});

test("missing snapshot and network errors leave controls retryable without inventing success", async () => {
  const h = harness();
  const missing = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  h.reply(0, {});
  await missing;
  assert.match([...h.state.interfaceAlertingEdits.values()][0].error, /Missing snapshot/);
  const network = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  h.requests[1].reject(new Error("Offline fixture"));
  await network;
  assert.match([...h.state.interfaceAlertingEdits.values()][0].error, /Offline fixture/);
  assert.equal(h.state.snapshotWritesPending, 0);
});

test("reversed responses for two ports cannot overwrite each other and converge through a fresh GET", async () => {
  const h = harness();
  const original = copy(h.state.snapshot);
  const first = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
  const second = h.context.saveInterfaceAlerting("rack-01", "port-2", false);
  const firstSnapshot = savedSnapshot(original, "port-0", false);
  const finalSnapshot = savedSnapshot(firstSnapshot, "port-2", false);
  h.reply(1, { snapshot: finalSnapshot });
  await second;
  assert.deepEqual(copy(h.state.snapshot), original);
  assert.equal(h.context.interfaceAlertingState(h.state.snapshot.devices[0], h.state.snapshot.devices[0].interfaces[2]).enabled, false);
  h.reply(0, { snapshot: firstSnapshot });
  await first;
  assert.deepEqual(copy(h.state.snapshot), original, "The late old response is not authoritative");
  h.fireRefresh();
  h.reply(2, finalSnapshot);
  await h.state.snapshotRequest;
  assert.deepEqual(copy(h.state.snapshot), finalSnapshot);
  assert.equal(h.state.interfaceAlertingEdits.size, 0);
});

for (const path of ["/api/mac-labels", "/api/topology/layout", "/api/alerts/active/ack"]) {
  test(`overlapping ${path} response cannot restore stale port policy`, async () => {
    const h = harness();
    const original = copy(h.state.snapshot);
    const edit = h.context.apiPostJson(path, { name: "Fixture edit" });
    const save = h.context.saveInterfaceAlerting("rack-01", "port-0", false);
    const snapshot = savedSnapshot(original, "port-0", false);
    h.reply(1, { snapshot });
    await save;
    h.reply(0, { snapshot: original });
    const result = await edit;
    assert.equal(h.context.applyActionSnapshot(result), false);
    h.fireRefresh();
    h.reply(2, snapshot);
    await h.state.snapshotRequest;
    assert.equal(h.state.snapshot.devices[0].interfaces[0].alerting_enabled, false);
  });
}

test("suppression has separate counts, no queue actions or recovered claim, and preserves stored states", () => {
  const h = harness();
  h.state.snapshot.alerts.push(
    { id: "resolved", title: "Old fault", detail: "Old", state: "resolved" },
    { id: "suppressed-active", title: "Muted active fault", detail: "Excluded", state: "active", suppressed: true, quality: "excluded" },
    { id: "acknowledged", title: "Open acknowledged fault", detail: "Open", state: "acknowledged" }
  );
  const before = copy(h.state.snapshot.alerts);
  assert.deepEqual(copy(h.context.getAlertCounts()), { active: 1, acknowledged: 1, resolved: 1, excluded: 2 });
  const queue = h.context.renderDashboardAlertDetail();
  assert.match(queue, /2 excluded/);
  assert.doesNotMatch(queue, /Excluded fault|Muted active fault|Old fault|recovered/i);
  assert.match(queue, /Port fault/);
  h.context.renderAlerts();
  const html = h.elements.get("alertList").innerHTML;
  assert.match(html, /aria-label="Excluded alerts"/);
  assert.match(html, /Port alerts disabled \/ Acknowledged/);
  assert.doesNotMatch(html, /data-alert-id="(?:muted|suppressed-active)"/);
  assert.deepEqual(copy(h.state.snapshot.alerts), before);
  h.context.renderKpis();
  assert.match(h.elements.get("kpiGrid").innerHTML, /1 acknowledged \/ 2 excluded/);
  h.state.snapshot.operational_summary.problems = [{ title: "Hidden fault", severity: "critical", suppressed: true }];
  h.context.renderDashboardOps();
  assert.doesNotMatch(h.elements.get("dashboardOpsGrid").innerHTML, /Hidden fault/);
  assert.match(h.elements.get("dashboardOpsGrid").innerHTML, /2 excluded alerts/);
  h.state.snapshot.alerts = h.state.snapshot.alerts.filter((alert) => alert.suppressed);
  assert.match(h.context.renderDashboardAlertDetail(), /No active alerts \/ 2 excluded/);
  assert.equal(h.context.getAlertCounts().resolved, 0);
});

test("isolated browser verifies carousel/grid identity, pending refresh, clicks, keyboard, retry and excluded labels", {
  skip: !process.env.WATCH_ME_BROWSER_PROOF_DIR,
  timeout: 90000
}, async (t) => {
  const output = resolve(process.env.WATCH_ME_BROWSER_PROOF_DIR);
  assert.ok(output.startsWith("/private/tmp/") || output.startsWith("/tmp/"), "Screenshots must stay in an isolated temporary directory");
  const root = fileURLToPath(new URL("../", import.meta.url));
  const modulePath = process.env.WATCH_ME_PLAYWRIGHT_MODULE
    || "/Users/francescos-dienstrechner/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright";
  const executablePath = process.env.WATCH_ME_CHROME_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const { chromium } = createRequire(import.meta.url)(modulePath);
  const fixtureSource = source.slice(0, source.lastIndexOf("\nselectPatternBreakImage();"))
    + "\nwindow.portFixture = { appState, renderAll, renderPresentationDevices, setMonitorViewMode, loadSnapshot, switchView }; bindEvents();";
  let serverSnapshot = fixture();
  const posts = [];
  const unexpected = [];
  let snapshotRequests = 0;
  const browser = await chromium.launch({ headless: true, executablePath });
  mkdirSync(output, { recursive: true });
  try {
    const context = await browser.newContext({ serviceWorkers: "block", reducedMotion: "reduce" });
    await context.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (url.hostname !== "ports.fixture.test") { unexpected.push(url.href); return route.abort(); }
      const pathname = url.pathname;
      if (pathname === "/") return route.fulfill({ body: readFileSync(join(root, "web/index.html"), "utf8"), contentType: "text/html" });
      if (pathname === "/assets/app.js") return route.fulfill({ body: fixtureSource, contentType: "text/javascript" });
      if (pathname === "/assets/styles.css") return route.fulfill({ body: css, contentType: "text/css" });
      if (pathname === "/assets/presentation-scroll.mjs") return route.fulfill({ body: readFileSync(join(root, "web/presentation-scroll.mjs"), "utf8"), contentType: "text/javascript" });
      if (pathname.startsWith("/assets/media/")) return route.fulfill({
        body: readFileSync(join(root, "web/media", pathname.slice(14))),
        contentType: pathname.endsWith(".svg") ? "image/svg+xml" : pathname.endsWith(".png") ? "image/png" : "image/jpeg"
      });
      if (pathname === "/api/snapshot") { snapshotRequests++; return route.fulfill({ json: copy(serverSnapshot) }); }
      if (pathname === "/api/interface-alerting") { posts.push({ route, payload: route.request().postDataJSON() }); return; }
      if (pathname === "/favicon.ico") return route.fulfill({ status: 204 });
      unexpected.push(pathname);
      return route.fulfill({ status: 404, body: "Offline fixture blocks all other requests" });
    });
    const page = await context.newPage({ viewport: { width: 1440, height: 1000 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto("http://ports.fixture.test/");
    await page.evaluate((snapshot) => {
      const api = window.portFixture;
      api.appState.snapshot = snapshot;
      api.appState.initialViewReady = true;
      api.appState.topologyLayoutMigrationPending = false;
      api.renderAll();
      api.switchView("devices", "auto");
    }, serverSnapshot);
    await page.waitForFunction(() => window.portFixture && document.querySelector("[data-interface-alerting]"));
    assert.equal(await page.locator("[data-device-card-id=endpoint-test] [data-interface-alerting]").count(), 0);
    const checkbox = page.locator('[data-interface-alerting][data-interface-id="port-0"]');
    const capture = async () => page.evaluate(() => {
      const card = document.querySelector("[data-device-card-id=rack-01]");
      const endpoint = document.querySelector("[data-device-card-id=endpoint-test]");
      const form = endpoint.querySelector("[data-mac-label-form]");
      const draft = form.elements.name;
      draft.value = "Unsaved fixture label";
      const scroll = card.querySelector(".device-card-scroll");
      const checkbox = card.querySelector("[data-interface-id=port-0]");
      scroll.scrollTop = checkbox.closest("li").offsetTop - scroll.offsetTop - 100;
      window.portRefs = { card, endpoint, form, draft, scroll, checkbox, row: checkbox.closest("li") };
    });
    const identity = async () => page.evaluate(() => {
      const refs = window.portRefs;
      return {
        card: document.querySelector("[data-device-card-id=rack-01]") === refs.card,
        endpoint: document.querySelector("[data-device-card-id=endpoint-test]") === refs.endpoint,
        form: refs.endpoint.querySelector("[data-mac-label-form]") === refs.form,
        draft: refs.form.elements.name === refs.draft && refs.draft.value === "Unsaved fixture label",
        checkbox: refs.card.querySelector("[data-interface-id=port-0]") === refs.checkbox,
        row: refs.checkbox.closest("li") === refs.row,
        focus: document.activeElement === refs.checkbox,
        scroll: refs.scroll.scrollTop,
        history: window.portFixture.appState.historyOverlayOpen,
        drag: window.portFixture.appState.deviceCarouselDrag
      };
    });
    for (const mode of ["carousel", "grid"]) {
      await page.evaluate((mode) => window.portFixture.setMonitorViewMode(mode), mode);
      await capture();
      const index = posts.length;
      if (mode === "carousel") await checkbox.click();
      else { await checkbox.focus(); await checkbox.press("Space"); }
      await page.waitForFunction(() => window.portFixture.appState.snapshotWritesPending === 1);
      assert.equal(posts.length, index + 1);
      const desired = mode !== "carousel";
      assert.deepEqual(posts[index].payload, { device_id: "rack-01", interface_id: "port-0", enabled: desired });
      const pendingIdentity = await identity();
      for (const key of ["card", "endpoint", "form", "draft", "checkbox", "row", "focus"]) assert.equal(pendingIdentity[key], true, `${mode} pending ${key}`);
      assert.equal(pendingIdentity.history, false);
      assert.equal(pendingIdentity.drag, null);
      await checkbox.press("Space");
      assert.equal(await checkbox.isChecked(), desired, "Repeated Space cannot change an in-flight choice");
      assert.equal(posts.length, index + 1);
      const getCount = snapshotRequests;
      await page.evaluate(async () => { await window.portFixture.loadSnapshot(); window.portFixture.renderPresentationDevices(); });
      assert.equal(snapshotRequests, getCount, "Refresh must be deferred during save");
      const refreshed = await identity();
      assert.equal(refreshed.scroll, pendingIdentity.scroll);
      assert.equal(refreshed.focus, true);
      serverSnapshot = savedSnapshot(serverSnapshot, "port-0", desired);
      await posts[index].route.fulfill({ json: { snapshot: serverSnapshot, interface_alerting: posts[index].payload } });
      await page.waitForFunction(() => window.portFixture.appState.interfaceAlertingEdits.size === 0 && window.portFixture.appState.snapshotRequest === null);
      const saved = await identity();
      for (const key of ["card", "endpoint", "form", "draft", "checkbox", "row", "focus"]) assert.equal(saved[key], true, `${mode} saved ${key}`);
      assert.equal(saved.scroll, pendingIdentity.scroll);
      assert.equal(saved.history, false);
      assert.equal(saved.drag, null);
      assert.equal(await checkbox.isChecked(), desired);
      assert.match(await page.locator("[data-device-card-id=rack-01] .device-facts").textContent(), desired ? /1 excluded/ : /2 excluded/);
      assert.match(await page.locator('[data-tone="orange"] .dashboard-card-foot').textContent(), desired ? /1 excluded/ : /2 excluded/);
      await page.screenshot({ path: join(output, `port-alerts-${mode}.png`), animations: "disabled" });
    }
    const failureIndex = posts.length;
    await checkbox.click();
    await page.waitForFunction(() => window.portFixture.appState.snapshotWritesPending === 1);
    await posts[failureIndex].route.fulfill({ status: 503, json: { detail: "Fixture rejection; retry available" } });
    await page.waitForFunction(() => document.querySelector(".device-interface-alerting.is-error"));
    assert.equal(await checkbox.isChecked(), true);
    assert.equal(await checkbox.getAttribute("aria-disabled"), "false");
    assert.match(await checkbox.locator("../..").textContent(), /Save failed/);
    assert.equal((await identity()).focus, true);
    await checkbox.press("Space");
    await page.waitForFunction(() => window.portFixture.appState.snapshotWritesPending === 1);
    serverSnapshot = savedSnapshot(serverSnapshot, "port-0", false);
    await posts[failureIndex + 1].route.fulfill({ json: { snapshot: serverSnapshot } });
    await page.waitForFunction(() => window.portFixture.appState.interfaceAlertingEdits.size === 0);
    assert.equal(await checkbox.isChecked(), false);
    assert.equal(await page.locator(".device-interface-alerting.is-error").count(), 0);
    assert.match(await page.locator('[data-tone="orange"] .dashboard-card-foot').textContent(), /0 acknowledged \/ 2 excluded/);
    assert.equal(await page.locator('[data-tone="orange"] .dashboard-card-value').textContent(), "0");
    assert.equal(await page.locator(".dashboard-alert-detail [data-alert-action]").count(), 0);
    assert.equal(await page.locator(".dashboard-alert-list").count(), 0);
    assert.match(await page.locator(".dashboard-alert-detail").textContent(), /No active alerts \/ 2 excluded/);
    for (const [name, width, height] of [["desktop", 1440, 1000], ["mobile", 390, 844], ["narrow", 320, 700]]) {
      await page.setViewportSize({ width, height });
      await page.evaluate(() => window.portFixture.renderPresentationDevices());
      await checkbox.scrollIntoViewIfNeeded();
      const layout = await checkbox.locator("../..").evaluate((control) => {
        const label = control.querySelector("label");
        const status = control.querySelector("[data-interface-alerting-status]");
        const a = label.getBoundingClientRect(), b = status.getBoundingClientRect();
        return { width: control.clientWidth, overflow: control.scrollWidth > control.clientWidth + 1,
          overlap: Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1 };
      });
      assert.ok(layout.width > 0, name);
      assert.equal(layout.overflow, false, name);
      assert.equal(layout.overlap, false, name);
      await page.screenshot({ path: join(output, `port-alerts-${name}.png`), animations: "disabled" });
    }
    assert.equal((await identity()).history, false);
    assert.deepEqual(errors, []);
    assert.deepEqual(unexpected, [], "No backend, history, network device or external resource may be contacted");
    t.diagnostic(`Offline browser screenshots: ${output}`);
  } finally {
    await browser.close();
  }
});
