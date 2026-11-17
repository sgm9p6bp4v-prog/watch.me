import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const source = readFileSync(new URL("../web/app.js", import.meta.url), "utf8");
const css = readFileSync(new URL("../web/styles.css", import.meta.url), "utf8");
const definitions = source.slice(source.indexOf("const TOPOLOGY_LAYOUT_VERSION"), source.lastIndexOf("\nselectPatternBreakImage();"));
const NOW = 1_791_537_600;
const copy = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };

function harness() {
  let now = NOW;
  let timerId = 0;
  const timers = new Map();
  const requests = [];
  const sockets = [];
  const navigation = [];
  const elements = new Map();
  const parseCards = (html) => Array.from(html.matchAll(/<article([^>]*)>([\s\S]*?)<\/article>/g), (match) => {
    const card = new Element();
    card.attributes = match[1];
    card.dataset.historyInterface = match[1].match(/data-history-interface="([^"]*)"/)?.[1];
    card._html = match[2];
    return card;
  });
  class Element {
    constructor() {
      this.dataset = {};
      this.children = [];
      this.scrollTop = 0;
      this.scrollLeft = 0;
      this.textContent = "";
      this._html = "";
      this.attributes = "";
      this.writes = 0;
      this.classList = { toggle() {}, add() {}, remove() {} };
    }
    get innerHTML() { return this.children.length ? this.children.map((child) => child.outerHTML).join("") : this._html; }
    set innerHTML(value) {
      this._html = value;
      this.writes++;
      this.children = parseCards(value);
      this.children.forEach((child) => { child.parent = this; });
    }
    get outerHTML() { return `<article${this.attributes}>${this.innerHTML}</article>`; }
    insertBefore(node, before) {
      node.remove();
      this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, node);
      node.parent = this;
    }
    remove() {
      if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1);
      this.parent = null;
    }
  }
  for (const id of ["deviceHistory", "historyDeviceName", "historyDeviceMeta", "historyInterfaceList", "historyWindowLabel", "backendState", "eventStreamState"]) {
    elements.set(id, new Element());
  }
  const document = {
    body: new Element(),
    activeElement: { value: "Unsaved label", selectionStart: 2, selectionEnd: 5 },
    getElementById: (id) => elements.get(id) || null,
    querySelector: (selector) => selector === "#deviceHistory .history-head > div > span" ? elements.get("historyWindowLabel") : null,
    createElement: () => ({ content: { children: [] }, set innerHTML(html) { this.content.children = parseCards(html); } })
  };
  const setTimer = (fn, delay, kind) => {
    const id = timerId++;
    timers.set(id, { fn, delay, kind });
    return id;
  };
  const location = { protocol: "http:", host: "fixture.test", pathname: "/", search: "", hash: "" };
  const context = vm.createContext({
    AbortController,
    Date: class extends Date { static now() { return now * 1000; } },
    window: {
      location,
      matchMedia: () => ({ matches: false }),
      localStorage: { getItem: () => null },
      setTimeout: (fn, delay) => setTimer(fn, delay, "timeout"),
      clearTimeout: (id) => timers.delete(id),
      setInterval: (fn, delay) => setTimer(fn, delay, "interval"),
      clearInterval: (id) => timers.delete(id)
    },
    history: { pushState: (_state, _title, url) => { location.hash = url.startsWith("#") ? url : ""; } },
    document,
    PresentationScroll: class {},
    recordNavigation: (...args) => navigation.push(args),
    fetch: (path, options) => new Promise((resolve, reject) => {
      const request = { path, options, resolve, reject };
      requests.push(request);
      options.signal?.addEventListener("abort", () => reject(new Error("Request aborted")), { once: true });
    }),
    WebSocket: class {
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this.listeners = new Map();
        this.closeCount = 0;
        sockets.push(this);
      }
      addEventListener(type, fn) { this.listeners.set(type, fn); }
      emit(type) {
        if (type === "open") this.readyState = 1;
        if (type === "close") this.readyState = 3;
        return this.listeners.get(type)?.();
      }
      close() { this.closeCount++; this.emit("close"); }
    }
  });
  vm.runInContext(definitions, context);
  vm.runInContext(`
    renderAll = () => renderDeviceHistory();
    renderKpis = () => {};
    renderPresentationDashboard = () => {};
    cancelPresentationScroll = () => {};
    enterPresentationMode = (...args) => recordNavigation(...args);
    switchView = (...args) => recordNavigation(...args);
  `, context);
  const state = vm.runInContext("appState", context);
  state.snapshot.devices = [{ id: "a", name: "Switch A", interfaces: [] }, { id: "b", name: "Endpoint B", interfaces: [] }];
  const reply = (index, payload) => requests[index].resolve({ ok: true, json: async () => payload });
  const fire = (id) => {
    const timer = timers.get(id);
    assert.ok(timer, `Timer ${id} must exist`);
    if (timer.kind === "timeout") timers.delete(id);
    return timer.fn();
  };
  const payload = (id = "a", samples = [{ ts: now, in_bps: 10, out_bps: 30, quality: "ok", source: "snmp" }]) => ({
    device: { id, name: id === "a" ? "Switch A" : "Endpoint B" },
    window_seconds: 3600,
    interfaces: [{ id: "port-1", name: "Port 1", if_high_speed: 1000, samples }]
  });
  return { context, state, document, Element, elements, timers, requests, sockets, navigation, reply, fire, payload, advance: (seconds) => { now += seconds; } };
}

test("unknown, missing, stale and malformed traffic never become measured zero", () => {
  const h = harness();
  for (const value of [null, undefined, "", " ", false, true, -1, NaN, Infinity, "invalid", {}, []]) {
    assert.equal(h.context.historySampleValue({ in_bps: value }), null);
  }
  for (const quality of ["missing", "unknown", "stale", "invalid", "error", "unsupported"]) {
    assert.equal(h.context.historySampleValue({ in_bps: 0, quality }), null);
  }
  for (const source of ["cache", "cached", "fallback", "snapshot-fallback"]) {
    assert.equal(h.context.historySampleValue({ in_bps: 500, quality: "ok", source }), null);
  }
  assert.equal(h.context.historySampleValue({ in_bps: 0 }), 0);
  assert.equal(h.context.historySampleValue({ in_bps: "0", quality: "ok" }), 0);
  assert.equal(h.context.historySampleValue({ in_bps: 10, out_bps: 30 }, "in"), 10);
  assert.equal(h.context.historySampleValue({ in_bps: 10, out_bps: 30 }, "out"), 30);
  assert.equal(h.context.historySampleValue({ in_bps: 10, out_bps: 30, out_quality: "stale" }, "out"), null);
});

test("empty and invalid-only buckets are gaps, valid zero is retained and partial buckets are explicit", () => {
  const h = harness();
  assert.deepEqual(copy(h.context.historyBuckets([], "in", 18, NOW)).map((bucket) => bucket.value), Array(18).fill(null));
  const samples = [
    { ts: NOW, in_bps: 0, out_bps: null, quality: "ok", source: "snmp" },
    { ts: NOW - 1, in_bps: 100, out_bps: 300, quality: "stale", source: "snmp" }
  ];
  const rx = h.context.historyBuckets(samples, "in", 18, NOW);
  const tx = h.context.historyBuckets(samples, "out", 18, NOW);
  assert.equal(rx[17].value, 0);
  assert.equal(rx[17].gapCount, 1);
  assert.equal(tx[17].value, null);
  assert.equal(tx[17].gapCount, 2);
  assert.deepEqual(copy(rx[17].qualities), ["ok", "stale"]);
});

test("buckets exclude past/future/invalid timestamps without clamping and aggregate directional maxima", () => {
  const h = harness();
  const samples = [
    { ts: NOW - 3601, in_bps: 9000 }, { ts: NOW + 1, in_bps: 9000 },
    { ts: null, in_bps: 9000 }, { ts: "", in_bps: 9000 },
    { ts: NOW - 3600, in_bps: 0, out_bps: 1 },
    { ts: NOW - 3, in_bps: 10, out_bps: 30 }, { ts: NOW, in_bps: 20, out_bps: 5 }
  ];
  const before = copy(samples);
  const rx = h.context.historyBuckets(samples, "in", 18, NOW);
  const tx = h.context.historyBuckets(samples, "out", 18, NOW);
  assert.equal(rx[0].value, 0);
  assert.equal(rx[0].sampleCount, 1);
  assert.equal(rx[17].value, 20);
  assert.equal(tx[17].value, 30);
  assert.deepEqual(samples, before);
  assert.equal(rx.filter((bucket) => bucket.value !== null).length, 2);
});

test("bubble grid has distinct gap, zero and partial states and exposes bucket source/quality", () => {
  const h = harness();
  const buckets = h.context.historyBuckets([{ ts: NOW, in_bps: 0, quality: "ok", source: "snmp" }], "in", 18, NOW);
  const grid = h.context.renderHistoryGrid(buckets, 1000, "RX", NOW, 3600);
  assert.equal((grid.match(/class="history-pill/g) || []).length, 126);
  assert.equal((grid.match(/is-gap/g) || []).length, 119);
  assert.equal((grid.match(/is-zero/g) || []).length, 1);
  assert.match(grid, /0 bps peak \(max\).*quality: ok; source: snmp/);
  assert.match(css, /\.history-pill\.is-gap\s*\{[^}]*dashed/);
  assert.match(css, /\.history-pill\.is-zero\s*\{[^}]*solid/);
});

test("history declares separate RX/TX, scale and aggregation while shared-port personal values remain unknown", () => {
  const h = harness();
  h.state.historyDeviceId = "b";
  h.state.deviceHistory = h.payload("b");
  Object.assign(h.state.deviceHistory.interfaces[0], { traffic_source: "switch-port", traffic_note: "Shared uplink <untrusted>", shared_port: true });
  h.context.renderDeviceHistory();
  const html = h.elements.get("historyInterfaceList").innerHTML;
  assert.match(html, /RX unknown/);
  assert.match(html, /TX unknown/);
  assert.match(html, /Last 60 min \/ 3 min 20 s buckets \/ per-bucket peak \(max\), not mean/);
  assert.match(html, /Scale: 0 - 1\.0 Gbps \(link capacity; shared RX\/TX\)/);
  assert.match(html, /Source: switch-port \/ Sample sources: snmp/);
  assert.match(html, /Quality: shared-aggregate/);
  assert.match(html, /Shared switchport aggregate \/ NOT individual endpoint traffic/);
  assert.match(html, /Shared uplink &lt;untrusted&gt;/);
  assert.equal((html.match(/role="img"/g) || []).length, 2);
});

test("legacy metadata remains unspecified and adaptive scale is declared, not silently attributed", () => {
  const h = harness();
  h.state.deviceHistory = h.payload("a", [{ ts: NOW, in_bps: 10, out_bps: 30 }]);
  h.state.deviceHistory.window_seconds = 1800;
  delete h.state.deviceHistory.interfaces[0].if_high_speed;
  h.context.renderDeviceHistory();
  const html = h.elements.get("historyInterfaceList").innerHTML;
  assert.match(html, /RX 10 bps/);
  assert.match(html, /TX 30 bps/);
  assert.match(html, /Last 30 min \/ 1 min 40 s buckets/);
  assert.equal(h.elements.get("historyWindowLabel").textContent, "Last 30 min");
  assert.match(html, /Scale: 0 - 30 bps \(adaptive observed peak; shared RX\/TX\)/);
  assert.match(html, /Quality: unspecified \(legacy\)/);
  assert.match(html, /Source: unspecified \(legacy\)/);
  assert.doesNotMatch(html, /individual endpoint measurement|Quality: ok/);
});

test("empty histories and cached fallback samples stay gaps with no fictitious observed peak", () => {
  const h = harness();
  for (const samples of [[], [{ ts: NOW, in_bps: 0, out_bps: 0, source: "snapshot-fallback", quality: "ok" }]]) {
    h.state.deviceHistory = h.payload("a", samples);
    delete h.state.deviceHistory.interfaces[0].if_high_speed;
    h.context.renderDeviceHistory();
    const html = h.elements.get("historyInterfaceList").innerHTML;
    assert.match(html, /RX unknown.*TX unknown/s);
    assert.match(html, /minimum display scale; no positive observations/);
    assert.equal((html.match(/class="history-pill is-zero"/g) || []).length, 1, "Only the legend has a zero swatch");
    assert.equal((html.match(/class="history-pill is-gap"/g) || []).length, 253);
  }
});

test("absent interface provenance can use existing switchport metadata without claiming endpoint measurements", () => {
  const h = harness();
  h.state.snapshot.devices[1].observed_traffic = { shared_port: true };
  h.state.snapshot.devices[1].interfaces = [{ id: "port-1", traffic_source: "switch-port", traffic_note: "Shared legacy port" }];
  h.state.deviceHistory = h.payload("b", [{ ts: NOW, in_bps: 10, out_bps: 30 }]);
  h.context.renderDeviceHistory();
  const html = h.elements.get("historyInterfaceList").innerHTML;
  assert.match(html, /Shared switchport aggregate \/ NOT individual endpoint traffic/);
  assert.match(html, /Source: switch-port \/ Sample sources: unspecified \(legacy\)/);
  assert.match(html, /Shared legacy port/);
});

test("latest values follow timestamp order and become unknown when stale without erasing valid old history", () => {
  const h = harness();
  h.state.deviceHistory = h.payload("a", [
    { ts: NOW, in_bps: 0, out_bps: null, quality: "ok" },
    { ts: NOW - 60, in_bps: 900, out_bps: 900, quality: "ok" }
  ]);
  h.context.renderDeviceHistory();
  assert.match(h.elements.get("historyInterfaceList").innerHTML, /RX 0 bps.*TX unknown/s);
  h.advance(121);
  h.context.renderDeviceHistory();
  const html = h.elements.get("historyInterfaceList").innerHTML;
  assert.match(html, /RX unknown.*TX unknown/s);
  assert.match(html, /Quality: stale \(older than 2 min\)/);
  assert.match(html, /900 bps peak \(max\)/);
});

test("latest sample quality and window quality are labelled independently", () => {
  const h = harness();
  h.state.deviceHistory = h.payload("a", [
    { ts: NOW - 500, in_bps: 100, out_bps: 300, quality: "stale" },
    { ts: NOW, in_bps: 10, out_bps: 30, quality: "ok" }
  ]);
  h.context.renderDeviceHistory();
  const html = h.elements.get("historyInterfaceList").innerHTML;
  assert.match(html, /Latest sample [^<]* \/ Quality: ok<\/small>/);
  assert.match(html, /Window quality: stale, ok/);
});

test("periodic history refresh retains selection, search, focused drafts, card identity and overlay scroll", async () => {
  const h = harness();
  h.state.selectedDeviceId = "a";
  h.state.monitorSearchQuery = "switch";
  const focus = h.document.activeElement;
  const opening = h.context.openDeviceHistory("b");
  assert.equal(h.state.historyOverlayOpen, true);
  h.reply(0, h.payload("b"));
  await opening;
  const card = h.elements.get("historyInterfaceList").children[0];
  h.elements.get("deviceHistory").scrollTop = 380;
  const timer = h.state.historyRefreshTimer;
  h.context.setHistoryOverlayOpen(true);
  assert.equal(h.state.historyRefreshTimer, timer);
  const refresh = h.fire(timer);
  h.reply(1, h.payload("b", [{ ts: NOW, in_bps: 300, out_bps: 400 }]));
  await refresh;
  assert.equal(h.state.selectedDeviceId, "a");
  assert.equal(h.state.selectedDeviceIndex, 0);
  assert.equal(h.state.monitorSearchQuery, "switch");
  assert.equal(h.document.activeElement, focus);
  assert.equal(focus.value, "Unsaved label");
  assert.equal(focus.selectionStart, 2);
  assert.equal(h.elements.get("historyInterfaceList").children[0], card);
  assert.equal(h.elements.get("deviceHistory").scrollTop, 380);
  assert.equal(h.navigation.length, 1);
  h.context.setHistoryOverlayOpen(false);
  assert.equal(h.state.historyRefreshTimer, null);
  assert.equal(h.timers.has(timer), false);
});

test("history refresh failure retains previous values and retries without duplicate in-flight GETs", async () => {
  const h = harness();
  const opening = h.context.openDeviceHistory("a");
  h.reply(0, h.payload());
  await opening;
  const previous = h.state.deviceHistory;
  const first = h.context.refreshDeviceHistory();
  assert.equal(h.context.refreshDeviceHistory(), first);
  assert.equal(h.requests.length, 2);
  h.requests[1].reject(new Error("API offline"));
  await first;
  assert.equal(h.state.deviceHistory, previous);
  assert.match(h.elements.get("historyDeviceMeta").textContent, /History refresh failed; retained data, retrying: API offline/);
  assert.match(h.elements.get("historyInterfaceList").innerHTML, /RX 10 bps/);
  const retry = h.fire(h.state.historyRefreshTimer);
  h.reply(2, h.payload());
  await retry;
  assert.equal(h.state.historyRefreshError, "");
});

test("switching history device serializes requests and rejects old responses; closing never reopens overlay", async () => {
  const h = harness();
  const a = h.context.openDeviceHistory("a");
  const b = h.context.openDeviceHistory("b");
  assert.equal(h.requests.length, 1);
  h.reply(0, h.payload("a"));
  await settle();
  assert.equal(h.state.deviceHistory, null);
  assert.equal(h.requests.length, 2);
  h.reply(1, h.payload("b"));
  await Promise.all([a, b]);
  assert.equal(h.state.deviceHistory.device.id, "b");
  const pending = h.context.refreshDeviceHistory();
  h.context.setHistoryOverlayOpen(false);
  h.reply(2, h.payload("b", [{ ts: NOW, in_bps: 999 }]));
  await pending;
  assert.equal(h.state.historyOverlayOpen, false);
  assert.equal(h.state.deviceHistory.interfaces[0].samples[0].in_bps, 10);
});

test("initial history errors retry, and close/reopen discards an obsolete same-device request", async () => {
  const h = harness();
  const opening = h.context.openDeviceHistory("a");
  h.requests[0].reject(new Error("No history yet"));
  await opening;
  assert.match(h.elements.get("historyInterfaceList").innerHTML, /History unavailable; retrying/);
  const old = h.context.refreshDeviceHistory();
  h.context.setHistoryOverlayOpen(false);
  const reopened = h.context.openDeviceHistory("a");
  h.reply(1, h.payload("a", [{ ts: NOW, in_bps: 999, out_bps: 999 }]));
  await settle();
  assert.equal(h.state.deviceHistory, null);
  assert.equal(h.requests.length, 3);
  h.reply(2, h.payload());
  await Promise.all([old, reopened]);
  assert.equal(h.state.deviceHistory.interfaces[0].samples[0].in_bps, 10);
});

test("mismatched history responses retain the previous device data and report a retryable error", async () => {
  const h = harness();
  const opening = h.context.openDeviceHistory("a");
  h.reply(0, h.payload());
  await opening;
  const previous = h.state.deviceHistory;
  const refresh = h.context.refreshDeviceHistory();
  h.reply(1, h.payload("b"));
  await refresh;
  assert.equal(h.state.deviceHistory, previous);
  assert.equal(h.state.historyRefreshError, "History device mismatch");
});

test("failed initial snapshot still starts retry and WebSocket, then restores the requested view on recovery", async () => {
  const h = harness();
  h.context.window.location.hash = "#dashboard";
  const first = h.context.startLiveUpdates();
  h.requests[0].reject(new Error("Initial failure"));
  await assert.rejects(first, /Initial failure/);
  assert.equal(h.sockets.length, 1);
  assert.notEqual(h.state.snapshotRefreshTimer, null);
  assert.match(h.elements.get("backendState").textContent, /Snapshot unavailable; retrying/);
  const timer = h.state.snapshotRefreshTimer;
  h.context.startSnapshotRefresh();
  assert.equal(h.state.snapshotRefreshTimer, timer);
  const retry = h.fire(timer);
  h.reply(1, { ...copy(h.state.snapshot), mode: "live" });
  await retry;
  assert.equal(h.state.snapshot.mode, "live");
  assert.deepEqual(h.navigation, [["dashboard", "auto"]]);
});

test("snapshot timer and WebSocket event bursts coalesce, and old GET cannot overwrite an action response", async () => {
  const h = harness();
  const first = h.context.startLiveUpdates();
  assert.equal(h.context.loadSnapshot(), first);
  const socket = h.sockets[0];
  socket.emit("open");
  socket.emit("message");
  socket.emit("message");
  h.fire(h.state.snapshotRefreshTimer);
  assert.equal(h.requests.length, 1);
  const action = { ...copy(h.state.snapshot), mode: "action-newer" };
  h.state.snapshot = action;
  h.reply(0, { ...copy(action), mode: "stale-get" });
  await first;
  assert.equal(h.state.snapshot, action);
  const next = h.context.loadSnapshot();
  h.reply(1, { ...copy(action), mode: "fresh-get" });
  await next;
  assert.equal(h.state.snapshot.mode, "fresh-get");
});

test("refresh timeout releases the single-flight request so subsequent periodic retry can recover", async () => {
  const h = harness();
  const first = h.context.startLiveUpdates();
  const timeout = [...h.timers].find(([, timer]) => timer.kind === "timeout" && timer.delay === 15000)[0];
  h.fire(timeout);
  await assert.rejects(first, /Request aborted/);
  assert.equal(h.state.snapshotRequest, null);
  const next = h.fire(h.state.snapshotRefreshTimer);
  h.reply(1, copy(h.state.snapshot));
  await next;
  assert.equal(h.state.initialViewReady, true);
});

test("WebSocket error/close schedules one bounded exponential retry and ignores obsolete socket events", async () => {
  const h = harness();
  h.context.connectEvents();
  h.context.connectEvents();
  assert.equal(h.sockets.length, 1);
  for (const expectedDelay of [1000, 2000, 4000, 8000, 16000, 30000, 30000]) {
    const socket = h.sockets.at(-1);
    socket.emit("error");
    const retry = h.state.eventReconnectTimer;
    socket.emit("close");
    socket.emit("error");
    h.context.connectEvents();
    assert.equal(h.state.eventReconnectTimer, retry);
    assert.equal(h.timers.get(retry).delay, expectedDelay);
    assert.equal(h.timers.size, 1);
    h.fire(retry);
    socket.emit("open");
    socket.emit("message");
    assert.equal(h.requests.length, 0);
  }
  const connected = h.sockets.at(-1);
  connected.emit("open");
  assert.equal(h.state.eventReconnectAttempt, 0);
  assert.match(h.elements.get("eventStreamState").textContent, /WebSocket connected \(connection only\)/);
  h.requests[0].reject(new Error("Snapshot failed while WS connected"));
  await settle();
  assert.match(h.elements.get("eventStreamState").textContent, /WebSocket connected \(connection only\)/);
  connected.emit("close");
  assert.equal(h.timers.get(h.state.eventReconnectTimer).delay, 1000);
});

test("WebSocket constructor failure retries independently of a failed initial snapshot", async () => {
  const h = harness();
  h.context.WebSocket = class { constructor() { throw new Error("Unavailable socket"); } };
  const first = h.context.startLiveUpdates();
  h.requests[0].reject(new Error("Offline"));
  await assert.rejects(first, /Offline/);
  const timer = h.state.eventReconnectTimer;
  assert.equal(h.timers.get(timer).delay, 1000);
  h.fire(timer);
  assert.equal(h.timers.get(h.state.eventReconnectTimer).delay, 2000);
  assert.notEqual(h.state.snapshotRefreshTimer, null);
});

test("monitor formatters and complete totals distinguish unavailable observations from measured zero", () => {
  const h = harness();
  for (const value of [null, undefined, "", " ", false, NaN, Infinity, -1, "invalid"]) {
    assert.equal(h.context.formatBps(value), "unknown");
    assert.equal(h.context.formatRate(value, "errors"), "unknown");
  }
  assert.equal(h.context.formatBps(0), "0 bps");
  assert.equal(h.context.formatRate(0, "errors"), "0 errors/s");
  assert.notEqual(h.context.formatRate(0.00001, "errors"), "0 errors/s");
  const missing = h.context.getDeviceSummary({ interfaces: [{ in_bps: null, out_bps: null, in_errors: null, out_errors: null }] });
  assert.equal(missing.inBps, null);
  assert.equal(missing.outBps, null);
  assert.equal(missing.errors, null);
  assert.equal(missing.errorRate, null);
  assert.equal(h.context.getDeviceSummary({ interfaces: [] }).inBps, null);
  const partial = h.context.getDeviceSummary({ interfaces: [{ in_bps: 123, out_bps: 0 }, { in_bps: null, out_bps: 0 }] });
  assert.equal(partial.inBps, null, "A partial sum must not masquerade as a complete device total");
  assert.equal(partial.outBps, 0);
  const stale = h.context.getDeviceSummary({ interfaces: [{ in_bps: 99, out_bps: 99, in_error_rate: 1, out_error_rate: 1, measurement_quality: "stale" }] });
  assert.equal(stale.inBps, null);
  assert.equal(stale.errorRate, null);
});

test("parent quality enums and per-metric metadata remain visible without manufacturing traffic", () => {
  const h = harness();
  for (const quality of ["unverified", "estimated", "demo"]) {
    const sample = { ts: NOW, in_bps: 10, out_bps: null, quality, source: "snmp" };
    assert.equal(h.context.historySampleValue(sample), 10);
    assert.equal(h.context.historySampleValue(sample, "out"), null);
    h.state.deviceHistory = h.payload("a", [sample]);
    h.context.renderDeviceHistory();
    assert.match(h.elements.get("historyInterfaceList").innerHTML, new RegExp(`Quality: ${quality}`));
  }
  const sample = { ts: NOW, in_bps: 10, out_bps: 30, quality: "ok", source: "snmp", metrics: [
    { metric: "interface.in_bps", quality: "unverified", source: "snmp-counter" },
    { metric: "interface.out_bps", quality: "missing", source: "snmp-counter" }
  ] };
  assert.equal(h.context.historySampleValue(sample, "in"), 10);
  assert.equal(h.context.historySampleValue(sample, "out"), null);
  h.state.deviceHistory = h.payload("a", [sample]);
  h.context.renderDeviceHistory();
  const html = h.elements.get("historyInterfaceList").innerHTML;
  assert.match(html, /Quality: RX unverified \/ TX missing/);
  assert.match(html, /Sample sources: snmp-counter/);
  assert.match(html, /RX 10 bps.*TX unknown/s);
  assert.equal(h.context.historySampleValue({ ...sample, quality: "shared-aggregate" }), null);
  assert.equal(h.context.historySampleValue({ ...sample, shared_port: true }), null);
});

test("shared switch-port aggregates never become personal endpoint traffic, even in legacy payloads", () => {
  const h = harness();
  const endpoint = { id: "b", device_type: "endpoint", observed_traffic: {
    shared_port: true, switch_device_id: "switch", switch_interface_id: "uplink",
    switch_in_bps: 10, switch_out_bps: 30, endpoint_in_bps: 900, endpoint_out_bps: 900
  }, interfaces: [{ id: "nic", shared_port: true, traffic_source: "switch-port", switch_device_id: "switch", switch_interface_id: "uplink", in_bps: 900, out_bps: 900 }] };
  h.state.snapshot.devices = [endpoint, { id: "switch", interfaces: [{ id: "uplink", in_bps: 10, out_bps: 30, measurement_quality: "ok" }] }];
  const text = h.context.formatEndpointTraffic(endpoint);
  assert.match(text, /Endpoint RX unknown \/ TX unknown; switch-port aggregate RX 10 bps \/ TX 30 bps/);
  assert.doesNotMatch(text, /900/);
  const ifaceText = h.context.formatInterfaceTraffic(endpoint.interfaces[0], endpoint);
  assert.match(ifaceText, /switch-port aggregate RX 10 bps \/ TX 30 bps/);
  assert.doesNotMatch(ifaceText, /900/);
  assert.equal(h.context.getDeviceSummary(endpoint).inBps, null);
  h.state.snapshot.devices[1].interfaces[0].measurement_quality = "stale";
  assert.match(h.context.formatInterfaceTraffic(endpoint.interfaces[0], endpoint), /switch-port aggregate RX unknown \/ TX unknown/);
});

test("history retains explicitly non-shared old samples but never displays current shared-port personal values", () => {
  const h = harness();
  h.state.deviceHistory = h.payload("a", [
    { ts: NOW - 500, in_bps: 10, out_bps: 30, quality: "ok", shared_port: false },
    { ts: NOW, in_bps: 900, out_bps: 900, quality: "shared-aggregate", shared_port: true }
  ]);
  h.state.deviceHistory.interfaces[0].shared_port = true;
  h.context.renderDeviceHistory();
  const html = h.elements.get("historyInterfaceList").innerHTML;
  assert.match(html, /RX unknown.*TX unknown/s);
  assert.match(html, /10 bps peak \(max\)/);
  assert.match(html, /30 bps peak \(max\)/);
  assert.doesNotMatch(html, /900 bps/);
});

test("monitor interface and device detail display rates per second and unknown missing counters", () => {
  const h = harness();
  const device = { id: "a", name: "Switch A", interfaces: [{
    id: "port-1", name: "Port 1", in_bps: null, out_bps: 0, in_errors: 999, out_errors: 999,
    in_discards: 999, out_discards: 999, in_error_rate: 0.25, out_error_rate: 0.75,
    in_discard_rate: null, out_discard_rate: 0, measurement_quality: "ok"
  }] };
  const html = h.context.renderPresentationDeviceInterfaces(device);
  assert.match(html, /RX unknown \/ TX 0 bps/);
  assert.match(html, /Error rate: 1 errors\/s \/ Discard rate: unknown/);
  assert.doesNotMatch(html, /1998|0 discards|NaN/);
  h.state.snapshot.devices = [device];
  h.state.selectedDeviceId = "a";
  h.elements.set("deviceDetail", new h.Element());
  h.elements.set("deviceDetailTitle", new h.Element());
  vm.runInContext("bindMacLabelForms = () => {};", h.context);
  h.context.renderDeviceDetail();
  assert.match(h.elements.get("deviceDetail").innerHTML, /Error rate: 1 errors\/s/);
  assert.match(h.elements.get("deviceDetail").innerHTML, /Discard rate: unknown/);
});

test("monitor cards separate personal unknown traffic from the shared port aggregate and preserve rate units", () => {
  const h = harness();
  for (const id of ["presentationDevices", "devicesTrack", "devicesCarousel"]) h.elements.set(id, new h.Element());
  vm.runInContext(`
    updateMonitorViewControls = () => {};
    updateMonitorSearchControls = () => {};
    bindDeviceCarousel = () => {};
    bindMacLabelForms = () => {};
    updateDeviceCarousel = () => {};
    reconcileMonitorCards = (track, cards) => { track.innerHTML = cards.map(card => card.outerHTML).join(""); };
  `, h.context);
  h.state.snapshot.devices = [{ id: "a", name: "Shared endpoint", device_type: "endpoint", observed_traffic: {
    shared_port: true, switch_in_bps: 10, switch_out_bps: 30, endpoint_in_bps: null, endpoint_out_bps: null
  }, interfaces: [{ id: "nic", shared_port: true, measurement_quality: "shared-aggregate", in_bps: null, out_bps: null }] }];
  h.context.renderPresentationDevices();
  const html = h.elements.get("devicesTrack").innerHTML;
  assert.match(html, /<span>Traffic<\/span><strong>RX unknown<br>TX unknown/);
  assert.match(html, /Switch-port aggregate \/ NOT individual endpoint traffic/);
  assert.match(html, /RX 10 bps \/ TX 30 bps/);
  assert.match(html, /Error \/ discard rate<\/span><strong>unknown<br>unknown/);
  assert.doesNotMatch(html, /\b0 bps|\b0 errors|\b0 discards/);
});

test("monitoring status reports degraded collection and keeps topology evidence out of the menu", () => {
  const h = harness();
  for (const id of ["monitoringStatusButton", "monitoringStatusLabel", "monitoringStatusDetails"]) h.elements.set(id, new h.Element());
  h.state.snapshot.operational_summary = {
    poll_health: { status: "ok", poller_alive: true, progress_overdue: true, collection_stale: true, last_run: { status: "running" } },
    topology_evidence: { total_links: 11, score: 9, status: "mixed" },
    latest_data: { status: "partial", interfaces_total: 10, missing_interfaces: 2, stale_interfaces: 3, latest_sample_age_seconds: 5 },
    problems: []
  };
  h.state.snapshot.poll_runs = [{ status: "failed", finished_at: "2026-11-10T12:00:00Z" }, { status: "succeeded", finished_at: "2026-11-01T12:00:00Z" }];
  const { poll_health: poll, latest_data: latest } = h.state.snapshot.operational_summary;
  const check = (label, tone) => {
    h.context.renderMonitoringStatus();
    assert.equal(h.elements.get("monitoringStatusLabel").textContent, label);
    assert.equal(h.elements.get("monitoringStatusButton").dataset.status, tone);
  };
  check("Poll overdue", "down");
  let html = h.elements.get("monitoringStatusDetails").innerHTML;
  assert.match(html, /10 total \/ 2 missing \/ 3 stale/);
  assert.match(html, /Last successful poll<\/dt><dd>1 Nov 2026/);
  assert.doesNotMatch(html, /10 Nov|9%|Topology Evidence/);
  poll.progress_overdue = false;
  check("Collection stale", "warning");
  poll.poller_alive = false;
  check("Poller offline", "down");
  Object.assign(poll, { poller_alive: true, collection_stale: false });
  for (const [status, label, tone] of [["partial", "Partial data", "warning"], ["unknown", "Status unknown", "neutral"], ["stale", "Data stale", "warning"], ["fresh", "Monitoring", "ok"]]) {
    Object.assign(latest, { status, missing_interfaces: 0, stale_interfaces: 0 });
    check(label, tone);
  }
  latest.missing_interfaces = 1;
  check("Partial data", "warning");
  h.state.snapshotUnavailable = true;
  check("Data unavailable", "down");
  assert.match(h.elements.get("monitoringStatusDetails").innerHTML, /last received data/);
  h.state.snapshotUnavailable = false;
  h.state.snapshot.operational_summary = {};
  check("Status unknown", "neutral");
  html = h.elements.get("monitoringStatusDetails").innerHTML;
  assert.match(html, /unknown total \/ unknown missing \/ unknown stale/);
});

test("Active Alerts separates monitoring failures from device alerts and topology evidence", () => {
  const h = harness();
  h.state.snapshot.operational_summary = {
    poll_health: { poller_alive: false },
    problems: [
      { title: "1 active alert(s)", detail: "Alert aggregate" },
      { title: "2 low-confidence link(s)", detail: "Topology aggregate" },
      { title: "Poller offline", detail: "Missing heartbeat" },
      { title: "Suppressed fault", suppressed: true }
    ]
  };
  const html = h.context.renderDashboardAlertDetail();
  assert.match(html, /Monitoring issues[\s\S]*Missing heartbeat[\s\S]*Alert queue[\s\S]*No active alerts/);
  assert.doesNotMatch(html, /Alert aggregate|Topology aggregate|Suppressed fault/);
});

test("threshold settings and in-app alert details use per-second rate keys, never lifetime counter values", () => {
  const h = harness();
  h.elements.set("pollingSettings", new h.Element());
  vm.runInContext("syncSeedVersionFields = () => {};", h.context);
  h.state.snapshot.settings.thresholds = { interface_error_counter: 999, interface_discard_counter: 999 };
  assert.deepEqual(copy(h.context.rateThresholds()), []);
  h.state.snapshot.settings.thresholds = { ...h.state.snapshot.settings.thresholds, interface_error_rate: 0.5, interface_discard_rate: 2 };
  h.context.renderSettings();
  const settings = h.elements.get("pollingSettings").innerHTML;
  assert.match(settings, /Interface error rate<\/dt><dd>0\.5 errors\/s/);
  assert.match(settings, /Interface discard rate<\/dt><dd>2 discards\/s/);
  assert.doesNotMatch(settings, /counter|999/);
  const alertDetail = h.context.renderDashboardAlertDetail();
  assert.match(alertDetail, /Interface error rate threshold: 0\.5 errors\/s/);
  assert.match(alertDetail, /Interface discard rate threshold: 2 discards\/s/);
  delete h.state.snapshot.settings.thresholds.interface_discard_rate;
  assert.match(h.context.renderAlertRateThresholds(), /Interface discard rate threshold: unknown/);
});

function topologyHarness(snapshot, migrationPending = false) {
  const h = harness();
  for (const id of ["showcaseMap", "showcaseMapPlane", "showcaseNodeLayer", "showcaseLinkLayer"]) {
    const element = new h.Element();
    Object.assign(element, { clientWidth: 1400, clientHeight: 900, style: { setProperty() {} } });
    h.elements.set(id, element);
  }
  Object.assign(h.context.window, { innerWidth: 1600, innerHeight: 900 });
  h.context.requestAnimationFrame = () => {};
  vm.runInContext("renderTopologyEvidencePanel = () => {}; bindShowcaseDrag = () => {}; bindShowcasePan = () => {};", h.context);
  Object.assign(h.state.snapshot, copy(snapshot));
  h.state.topologyLayoutMigrationPending = migrationPending;
  return h;
}

function savedTopologyFixture() {
  const devices = ["core", "rack"].map((id, index) => ({
    id, name: id, status: "up", layout: { x: 1800 + index * 1600, y: 1200, locked: false, source: "saved-map" }
  }));
  const links = [{ from: "core", to: "rack", status: "confirmed" }];
  for (let index = 0; index < 38; index++) {
    const id = `endpoint-${index}`;
    devices.push({ id, name: id, device_type: "endpoint", status: "observed",
      layout: { x: 1200 + index * 410, y: 2000 + index % 6 * 360, locked: index === 0, source: "saved-map" } });
    links.push({ from: "core", to: id, status: "confirmed" });
  }
  return { devices, links };
}

for (const migrationPending of [false, true]) {
  test(`ordinary topology refresh preserves all saved coordinates through structure changes (migration ${migrationPending})`, () => {
    const snapshot = savedTopologyFixture();
    const h = topologyHarness(snapshot, migrationPending);
    h.context.renderShowcaseTopology();
    const initial = copy(h.state.topologyPositions);
    for (const device of snapshot.devices) {
      assert.deepEqual(initial[device.id], { x: device.layout.x, y: device.layout.y }, device.id);
    }
    h.state.topologyZoomUserSet = true;
    h.state.topologyZoom = 0.4;
    h.state.topologyPan = { x: -400, y: -300 };
    h.state.snapshot.devices.push({ id: "new-endpoint", name: "New endpoint", device_type: "endpoint", status: "observed",
      layout: { x: 1, y: 2, source: "inventory", locked: false } });
    h.state.snapshot.links.push({ from: "rack", to: "new-endpoint", status: "confirmed" });
    h.state.snapshot.links.find((link) => link.to === "endpoint-1").from = "rack";
    h.state.snapshot.devices.reverse();
    h.context.renderShowcaseTopology();
    const refreshed = copy(h.state.topologyPositions);
    for (const [id, position] of Object.entries(initial)) assert.deepEqual(refreshed[id], position, id);
    const organic = h.context.computeShowcaseTopologyLayout(h.state.snapshot.devices, h.state.snapshot.links, 1400, 900, 240, 260);
    assert.deepEqual(refreshed["new-endpoint"], copy(organic.positions["new-endpoint"]));
    assert.ok(Number.isFinite(refreshed["new-endpoint"].x) && Number.isFinite(refreshed["new-endpoint"].y));
    assert.notDeepEqual(refreshed["new-endpoint"], { x: 1, y: 2 });
    assert.equal(h.state.topologyZoom, 0.4);
    assert.deepEqual(copy(h.state.topologyPan), { x: -400, y: -300 });
    h.context.renderShowcaseTopology();
    assert.deepEqual(copy(h.state.topologyPositions), refreshed);
    assert.equal(h.requests.length, 0, "Rendering must not issue a live layout write");

    h.context.renderShowcaseTopology({ resetLayout: true });
    for (const [id, position] of Object.entries(initial)) assert.notDeepEqual(copy(h.state.topologyPositions[id]), position, id);
  });
}

function addOrganicNegativeBranches(snapshot) {
  for (let index = 0; index < 8; index++) {
    const id = `new-switch-${index}`;
    snapshot.devices.push({ id, name: id, status: "up" });
    snapshot.links.push({ from: index ? `new-switch-${index - 1}` : "core", to: id, status: "confirmed" });
  }
}

test("negative organic branch bounds never shift saved endpoint/SMC coordinates on refresh or reload", () => {
  const snapshot = savedTopologyFixture();
  snapshot.devices.push({ id: "smc", name: "SMC", device_type: "media-server", status: "up",
    layout: { x: 24, y: 112, source: "saved-map", locked: false } });
  snapshot.links.push({ from: "core", to: "smc", status: "confirmed" });
  const h = topologyHarness(snapshot, true);
  const originalBounds = h.context.getTopologyBounds;
  const observedBounds = [];
  h.context.getTopologyBounds = (...args) => {
    const bounds = originalBounds(...args);
    observedBounds.push(bounds);
    return bounds;
  };
  const expanded = copy(snapshot);
  addOrganicNegativeBranches(expanded);
  const computed = h.context.computeShowcaseTopologyLayout(expanded.devices, expanded.links, 1400, 900, 240, 260);
  assert.ok(observedBounds.some((bounds) => bounds.minX < 0 || bounds.minY < 0), "Fixture must exercise negative organic bounds");
  for (const device of snapshot.devices) assert.deepEqual(copy(computed.positions[device.id]), { x: device.layout.x, y: device.layout.y }, device.id);
  for (const device of expanded.devices.filter((device) => !device.layout)) {
    assert.ok(computed.positions[device.id].x >= 240 && computed.positions[device.id].y >= 240, device.id);
  }
  h.context.renderShowcaseTopology();
  const baseline = copy(h.state.topologyPositions);
  Object.assign(h.state.snapshot, expanded);
  h.context.renderShowcaseTopology();
  for (const [id, position] of Object.entries(baseline)) assert.deepEqual(copy(h.state.topologyPositions[id]), position, id);
  const reloaded = topologyHarness(expanded, true);
  reloaded.context.renderShowcaseTopology();
  for (const device of snapshot.devices) assert.deepEqual(copy(reloaded.state.topologyPositions[device.id]), { x: device.layout.x, y: device.layout.y }, device.id);
});

for (const linked of [true, false]) {
  test(`negative saved coordinates stay absolute and remain reachable by fit/pan (links ${linked})`, () => {
    const snapshot = savedTopologyFixture();
    snapshot.devices.find((device) => device.id === "endpoint-0").layout = { x: -900, y: -700, source: "saved-map", locked: false };
    addOrganicNegativeBranches(snapshot);
    if (!linked) snapshot.links = [];
    const h = topologyHarness(snapshot);
    h.context.renderShowcaseTopology();
    for (const device of snapshot.devices.filter((device) => device.layout)) {
      assert.deepEqual(copy(h.state.topologyPositions[device.id]), { x: device.layout.x, y: device.layout.y }, device.id);
    }
    assert.ok(h.state.topologyLogicalSize.minX <= -900 && h.state.topologyLogicalSize.minY <= -700);
    const deviceMap = new Map(snapshot.devices.map((device) => [device.id, device]));
    for (const [id, position] of Object.entries(h.state.topologyPositions)) {
      const size = h.context.getTopologyLayoutNodeSize(id, deviceMap, 240, 260);
      const x = position.x * h.state.topologyZoom + h.state.topologyPan.x;
      const y = position.y * h.state.topologyZoom + h.state.topologyPan.y;
      assert.ok(x >= -0.01 && x + size.width * h.state.topologyZoom <= 1400.01, `${id} fits horizontally`);
      assert.ok(y >= -0.01 && y + size.height * h.state.topologyZoom <= 900.01, `${id} fits vertically`);
    }
    h.context.setShowcaseZoom(1);
    h.context.centerShowcaseOn({ x: -800, y: -600 });
    assert.ok(h.state.topologyPan.x > 0 && h.state.topologyPan.y > 0, "Pan must reach negative coordinates at inspection zoom");
    const position = h.state.topologyPositions["endpoint-0"];
    assert.ok(position.x + h.state.topologyPan.x >= 0 && position.y + h.state.topologyPan.y >= 0);
    assert.deepEqual(copy(position), { x: -900, y: -700 });
    h.state.topologyPositions["endpoint-0"] = { x: -1800, y: -2000 };
    h.context.renderShowcaseTopology();
    assert.deepEqual(copy(h.state.topologyPositions["endpoint-0"]), { x: -1800, y: -2000 }, "Retain an in-memory drag pending save");
    assert.ok(h.state.topologyLogicalSize.minX <= -1800 && h.state.topologyLogicalSize.minY <= -2000, "Fit/pan bounds must include retained positions");
  });
}

test("isolated browser fixture verifies truthful monitor/history/operational views and preserves drafts", {
  skip: !process.env.WATCH_ME_BROWSER_PROOF_DIR,
  timeout: 60000
}, async (t) => {
  const output = resolve(process.env.WATCH_ME_BROWSER_PROOF_DIR);
  assert.ok(output.startsWith("/private/tmp/") || output.startsWith("/tmp/"), "Browser proof output must be isolated in a temporary directory");
  const root = fileURLToPath(new URL("../", import.meta.url));
  const playwrightModule = process.env.WATCH_ME_PLAYWRIGHT_MODULE
    || "/Users/francescos-dienstrechner/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright";
  const executablePath = process.env.WATCH_ME_CHROME_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const { chromium } = createRequire(import.meta.url)(playwrightModule);
  const now = Date.now() / 1000;
  const interfaces = Array.from({ length: 12 }, (_, index) => ({
    id: `port-${index}`, name: `GigaEthernet0/${index + 1}`, if_alias: "Shared media-server uplink", if_high_speed: index === 2 ? null : 1000,
    in_bps: index === 0 ? null : 10, out_bps: index === 0 ? null : 30,
    in_error_rate: index === 0 ? null : 0.25, out_error_rate: index === 0 ? null : 0.75,
    in_discard_rate: null, out_discard_rate: 0, measurement_quality: index === 0 ? "shared-aggregate" : "unverified",
    traffic_source: index === 0 ? "switch-port" : "snmp", traffic_note: index === 0 ? "Two endpoints share the observed uplink" : "",
    shared_port: index === 0, switch_device_id: "switch", switch_interface_id: "uplink",
    samples: Array.from({ length: 18 }, (_, bucket) => ({
      ts: bucket === 17 ? now : now - 3550 + bucket * 200,
      in_bps: index === 0 || bucket === 14 ? null : bucket === 15 ? 0 : (bucket + 1) * 20_000_000,
      out_bps: index === 0 || bucket === 12 ? null : bucket === 15 ? 0 : (18 - bucket) * 25_000_000,
      quality: index === 0 ? "shared-aggregate" : bucket === 10 ? "stale" : "unverified", source: index === 0 ? "switch-port" : "snmp",
      shared_port: index === 0
    }))
  }));
  const device = { id: "b", name: "Rack 201 / Shared Endpoint", ip: "192.0.2.10", vendor: "Fixture", model: "Switch", device_type: "endpoint", asset_mac: "02:00:00:00:00:10", interfaces,
    observed_traffic: { shared_port: true, switch_device_id: "switch", switch_interface_id: "uplink", endpoint_in_bps: null, endpoint_out_bps: null } };
  const snapshot = { devices: [
    { ...device, id: "core-01", name: "Rack A", asset_mac: "02:00:00:00:00:01" }, device,
    { id: "switch", name: "Source switch", device_type: "switch", interfaces: [{ id: "uplink", in_bps: 200_000_000, out_bps: 300_000_000, measurement_quality: "ok", measurement_source: "snmp" }] }
  ], mode: "live", links: [], alerts: [], events: [], seeds: [], metric_catalog: [], runtime: {}, device_labels: {},
  settings: { polling: {}, security: {}, thresholds: { interface_error_rate: 0.5, interface_discard_rate: 2 } },
  operational_summary: {
    poll_health: { status: "ok", poller_alive: true, auto_poll: true, interval_seconds: 30, progress_overdue: true, collection_stale: true, last_run: { status: "running", successes: 0, failures: 1 } },
    topology_evidence: { total_links: 11, score: 9, status: "mixed" },
    latest_data: { status: "partial", interfaces_total: 10, missing_interfaces: 2, stale_interfaces: 3, latest_sample_age_seconds: 5 },
    problems: [{ severity: "critical", title: "Poll collection stalled", detail: "The worker is alive but has exceeded its collection deadline." }]
  } };
  const payload = { device, window_seconds: 3600, interfaces };
  const fixtureSource = source.slice(0, source.lastIndexOf("\nselectPatternBreakImage();"))
    + "\nwindow.frontendFixture = { appState, renderPresentationDevices, renderShowcaseTopology, setShowcaseZoom, centerShowcaseOn, openDeviceHistory, refreshDeviceHistory, loadSnapshot, setHistoryOverlayOpen, switchView, cancelLayoutSave: () => window.clearTimeout(topologyLayoutSaveTimer) }; bindEvents();";
  const browser = await chromium.launch({ headless: true, executablePath });
  const pageErrors = [];
  const viewports = [];
  let alertAttempts = 0;
  let finishFirstAlert;
  const firstAlert = new Promise((resolve) => { finishFirstAlert = resolve; });
  mkdirSync(output, { recursive: true });
  try {
    const context = await browser.newContext({ serviceWorkers: "block" });
    await context.route("**/*", async (route) => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === "/") return route.fulfill({ body: readFileSync(join(root, "web/index.html"), "utf8"), contentType: "text/html" });
      if (pathname === "/assets/app.js") return route.fulfill({ body: fixtureSource, contentType: "text/javascript" });
      if (pathname === "/assets/styles.css") return route.fulfill({ body: css, contentType: "text/css" });
      if (pathname === "/assets/presentation-scroll.mjs") return route.fulfill({ body: readFileSync(join(root, "web/presentation-scroll.mjs"), "utf8"), contentType: "text/javascript" });
      if (pathname.startsWith("/assets/media/")) return route.fulfill({
        body: readFileSync(join(root, "web/media", pathname.slice(14))),
        contentType: pathname.endsWith(".svg") ? "image/svg+xml" : pathname.endsWith(".png") ? "image/png" : "image/jpeg"
      });
      if (pathname === "/api/snapshot") return route.fulfill({ json: snapshot });
      if (pathname === "/api/notifications/test-alert") {
        assert.equal(route.request().method(), "POST");
        if (++alertAttempts === 1) {
          await firstAlert;
          return route.fulfill({ status: 504, json: { detail: "No SMTP confirmation from Windows (192.168.0.11:1025)." } });
        }
        return route.fulfill({ json: { status: "accepted", host: "192.168.0.11", port: 1025 } });
      }
      if (pathname === "/api/devices/b/history") return route.fulfill({ json: payload });
      return route.fulfill({ status: 404, body: "Fixture blocks all other resources" });
    });
    const page = await context.newPage({ viewport: { width: 1440, height: 1000 } });
    page.on("pageerror", (error) => pageErrors.push(error.message));
    await page.goto("http://frontend.fixture.test/");
    const interaction = await page.evaluate(async (snapshot) => {
      const api = window.frontendFixture;
      api.appState.snapshot = snapshot;
      api.appState.initialViewReady = true;
      api.appState.monitorSearchQuery = "rack";
      api.renderPresentationDevices();
      const draft = document.querySelector("[data-device-card-id=core-01] input[name=name]");
      draft.value = "Unsaved rack label";
      draft.focus({ preventScroll: true });
      draft.setSelectionRange(2, 5);
      const scroll = draft.closest(".device-card-scroll");
      scroll.scrollTop = 200;
      await api.openDeviceHistory("b", "auto");
      const overlay = document.getElementById("deviceHistory");
      overlay.scrollTop = 250;
      const card = overlay.querySelector(".history-interface-card");
      const scrollTop = scroll.scrollTop;
      await Promise.all([api.loadSnapshot(), api.refreshDeviceHistory()]);
      const result = {
        selected: api.appState.selectedDeviceId, query: api.appState.monitorSearchQuery, draft: draft.value,
        focused: document.activeElement === draft, selection: [draft.selectionStart, draft.selectionEnd], draftConnected: draft.isConnected,
        cardIdentity: overlay.querySelector(".history-interface-card") === card, overlayScroll: overlay.scrollTop, cardScrollPreserved: scroll.scrollTop === scrollTop,
        monitor: document.querySelector("[data-device-card-id=b] .device-facts").textContent
      };
      overlay.scrollTop = 0;
      window.clearInterval(api.appState.historyRefreshTimer);
      api.appState.historyRefreshTimer = null;
      return result;
    }, snapshot);
    assert.equal(interaction.selected, "core-01");
    assert.equal(interaction.query, "rack");
    assert.equal(interaction.draft, "Unsaved rack label");
    assert.deepEqual(interaction.selection, [2, 5]);
    for (const key of ["focused", "draftConnected", "cardIdentity", "cardScrollPreserved"]) assert.equal(interaction[key], true, key);
    assert.equal(interaction.overlayScroll, 250);
    assert.match(interaction.monitor, /RX unknownTX unknown/);
    assert.match(interaction.monitor, /Switch-port aggregate \/ NOT individual endpoint traffic/);
    assert.match(interaction.monitor, /RX 200 Mbps \/ TX 300 Mbps/);
    assert.match(interaction.monitor, /Error \/ discard rateunknownunknown/);

    await page.evaluate(() => {
      window.frontendFixture.switchView("devices", "auto");
      document.activeElement.blur();
    });
    const selectedDevice = () => page.evaluate(() => window.frontendFixture.appState.selectedDeviceId);
    await page.keyboard.press("ArrowRight");
    assert.equal(await selectedDevice(), "b");
    await page.keyboard.press("ArrowRight");
    assert.equal(await selectedDevice(), "b", "The filtered carousel does not wrap");
    await page.keyboard.press("ArrowLeft");
    assert.equal(await selectedDevice(), "core-01");
    await page.locator("#devicesSearchButton").click();
    const search = page.locator("#devicesSearchInput");
    await search.evaluate((input) => input.setSelectionRange(0, 0));
    await search.press("ArrowRight");
    assert.equal(await search.evaluate((input) => input.selectionStart), 1);
    assert.equal(await selectedDevice(), "core-01");
    await search.press("Escape");
    await page.locator("#devicesGridViewButton").click();
    await page.keyboard.press("ArrowRight");
    assert.equal(await selectedDevice(), "core-01", "Arrow navigation is disabled in grid mode");
    await page.locator("#devicesCarouselViewButton").click();

    for (const [name, width, height] of [["desktop", 1440, 1000], ["short-desktop", 1440, 800], ["tablet", 1024, 900], ["mobile", 390, 844], ["narrow", 320, 700]]) {
      await page.setViewportSize({ width, height });
      await page.evaluate(() => window.frontendFixture.setHistoryOverlayOpen(true, false));
      await page.screenshot({ path: join(output, `history-${name}.png`), animations: "disabled" });
      const history = await page.evaluate(() => {
        const overlay = document.getElementById("deviceHistory");
        const nodes = [...overlay.querySelectorAll(".history-interface-meta,.history-charts,.history-pill-grid,.history-chart-caption,.history-current strong")];
        const grid = overlay.querySelector(".history-pill-grid").getBoundingClientRect();
        return { overflow: overlay.scrollWidth > overlay.clientWidth + 1, overflowing: nodes.filter((node) => node.scrollWidth > node.clientWidth + 1).map((node) => node.className), grid: { width: grid.width, height: grid.height } };
      });
      assert.equal(history.overflow, false, name);
      assert.deepEqual(history.overflowing, [], name);
      assert.ok(history.grid.width > 0 && history.grid.height > 0, name);
      await page.evaluate(() => { window.frontendFixture.setHistoryOverlayOpen(false, false); window.frontendFixture.switchView("dashboard", "auto"); });
      await page.mouse.move(0, 0);
      await page.waitForFunction(() => [...document.querySelectorAll(".dashboard-card-icon")].every((image) => image.complete && image.naturalWidth > 0));
      await page.screenshot({ path: join(output, `dashboard-${name}.png`), animations: "disabled" });
      assert.equal(await page.locator("#dashboardOpsGrid").count(), 0);
      assert.equal(await page.getByRole("button", { name: "Send Test Email" }).count(), 0);
      assert.equal(await page.getByRole("button", { name: "Send Test Alert" }).count(), 1);
      const statusButton = page.locator("#monitoringStatusButton");
      const statusPanel = page.locator("#monitoringStatusPanel");
      assert.equal(await statusButton.textContent().then((text) => text.trim()), "Poll overdue");
      assert.equal(await statusButton.getAttribute("title"), "Monitoring status: Poll overdue");
      const heartbeat = await statusButton.evaluate((button) => {
        const icon = button.querySelector("svg");
        return {
          previous: button.previousElementSibling.textContent.trim(),
          next: button.nextElementSibling.textContent.trim(),
          size: icon.getBoundingClientRect().height,
          linkSize: Number.parseFloat(getComputedStyle(button.previousElementSibling).fontSize),
          stroke: getComputedStyle(icon).stroke,
          clippedLabel: getComputedStyle(button.querySelector("span")).clipPath
        };
      });
      assert.equal(heartbeat.previous, "Monitor", name);
      assert.equal(heartbeat.next, "Get Started", name);
      assert.equal(heartbeat.size, heartbeat.linkSize, name);
      assert.equal(heartbeat.stroke, "rgb(156, 32, 40)", name);
      assert.equal(heartbeat.clippedLabel, "inset(50%)", name);
      assert.equal(await statusPanel.isVisible(), false);
      await statusButton.click();
      assert.equal(await statusButton.getAttribute("aria-expanded"), "true");
      assert.match(await statusPanel.textContent(), /10 total \/ 2 missing \/ 3 stale/);
      const operational = await statusPanel.evaluate((panel) => {
        const rect = panel.getBoundingClientRect();
        const nav = panel.closest("nav");
        const buttons = [...nav.querySelectorAll("button")].filter((button) => button.offsetWidth > 0);
        const items = buttons.map((button) => (button.querySelector("svg, img") || button).getBoundingClientRect());
        return {
          fits: rect.left >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight,
          gaps: items.slice(1).map((item, index) => item.left - items[index].right),
          overflowing: [nav, panel, ...buttons].filter((node) => node.scrollWidth > node.clientWidth + 1).map((node) => node.className)
        };
      });
      assert.equal(operational.fits, true, name);
      assert.deepEqual(operational.overflowing, [], name);
      assert.ok(Math.max(...operational.gaps) - Math.min(...operational.gaps) < 1, name);
      await page.screenshot({ path: join(output, "monitoring-" + name + ".png"), animations: "disabled" });
      await page.keyboard.press("Escape");
      assert.equal(await statusPanel.isVisible(), false);
      assert.equal(await statusButton.evaluate((button) => button === document.activeElement), true);
      await page.mouse.move(0, 0);
      assert.match(await page.locator(".dashboard-monitoring-issues").textContent(), /Monitoring issues[\s\S]*Poll collection stalled/);
      assert.match(await page.locator(".dashboard-card-note").textContent(), /Poll overdue/);
      assert.match(await page.locator("#topologyEvidencePanel").textContent(), /Topology Evidence[\s\S]*9%/);
      assert.match(await page.locator(".dashboard-alert-thresholds").textContent(), /Interface error rate threshold: 0\.5 errors\/s/);
      const layout = await page.locator("#presentationDashboard").evaluate((section) => {
        const bands = [...section.children].map((node) => {
          const { x, y, width, height } = node.getBoundingClientRect();
          return { name: node.className, x, y, width, height };
        });
        const overlaps = [];
        for (let i = 0; i < bands.length; i++) {
          for (let j = i + 1; j < bands.length; j++) {
            const a = bands[i], b = bands[j];
            if (Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x) > 1
              && Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y) > 1) overlaps.push([a.name, b.name]);
          }
        }
        return { bands, overlaps, cards: section.querySelectorAll(".dashboard-card").length,
          assetsRendered: [...section.querySelectorAll("img")].every((image) => image.complete && image.naturalWidth > 0) };
      });
      assert.deepEqual(layout.overlaps, [], name);
      assert.equal(layout.assetsRendered, true, name);
      assert.equal(layout.cards, 4, name);
      if (name === "desktop") {
        const alertCard = page.locator('.dashboard-card[data-tone="orange"]');
        await alertCard.locator("h3").hover();
        await page.mouse.wheel(0, 460);
        await page.waitForFunction(() => {
          const rect = document.querySelector(".dashboard-monitoring-issues").getBoundingClientRect();
          return rect.top > 100 && rect.bottom < innerHeight;
        });
        await page.screenshot({ path: join(output, "dashboard-monitoring-issues.png"), animations: "disabled" });
        await page.mouse.move(0, 0);
      }
      viewports.push({ name, width, height, history, operational, layout });
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.evaluate(() => window.frontendFixture.switchView("dashboard", "auto"));
    const testAlertButton = page.getByRole("button", { name: "Send Test Alert" });
    const testAlertStatus = page.locator("#dashboardTestAlertStatus");
    await testAlertButton.click();
    assert.equal(await testAlertButton.isDisabled(), true);
    assert.equal(await testAlertStatus.textContent(), "Sending test alert to Windows...");
    await page.evaluate(() => window.frontendFixture.loadSnapshot());
    assert.equal(await testAlertButton.isDisabled(), true);
    finishFirstAlert();
    await page.waitForFunction(() => document.querySelector("#dashboardTestAlertStatus").classList.contains("error"));
    assert.match(await testAlertStatus.textContent(), /No SMTP confirmation from Windows/);
    await testAlertButton.click();
    await page.waitForFunction(() => document.querySelector("#dashboardTestAlertStatus").classList.contains("success"));
    assert.equal(await testAlertStatus.textContent(), "Test alert accepted by Mailpit on Windows (192.168.0.11:1025).");
    assert.equal(alertAttempts, 2);
    const topologyFixture = savedTopologyFixture();
    topologyFixture.devices.push({ id: "smc", name: "SMC", device_type: "media-server", status: "up",
      layout: { x: -600, y: -400, source: "saved-map", locked: false } });
    topologyFixture.links.push({ from: "core", to: "smc", status: "confirmed" });
    const expandedTopology = copy(topologyFixture);
    addOrganicNegativeBranches(expandedTopology);
    const topology = await page.evaluate(({ fixture, expanded }) => {
      const api = window.frontendFixture;
      Object.assign(api.appState.snapshot, fixture);
      api.appState.topologyLayoutMigrationPending = true;
      api.appState.topologyLayoutSignature = "";
      api.appState.topologyStructure = null;
      api.appState.topologyPositions = {};
      api.renderShowcaseTopology();
      const before = structuredClone(api.appState.topologyPositions);
      Object.assign(api.appState.snapshot, expanded);
      api.appState.snapshot.devices.push({ id: "new-endpoint", name: "New endpoint", device_type: "endpoint", status: "observed" });
      api.appState.snapshot.links.push({ from: "rack", to: "new-endpoint", status: "confirmed" });
      api.appState.snapshot.links.find((link) => link.to === "endpoint-1").from = "rack";
      api.renderShowcaseTopology();
      api.switchView("topology", "auto");
      api.cancelLayoutSave();
      return {
        before, after: structuredClone(api.appState.topologyPositions),
        rendered: Object.fromEntries([...document.querySelectorAll("[data-showcase-node]")].map((node) => [node.dataset.showcaseNode,
          { x: Number.parseFloat(node.style.left), y: Number.parseFloat(node.style.top) }]))
      };
    }, { fixture: topologyFixture, expanded: expandedTopology });
    for (const device of topologyFixture.devices) {
      const saved = { x: device.layout.x, y: device.layout.y };
      assert.deepEqual(topology.before[device.id], saved, device.id);
      assert.deepEqual(topology.after[device.id], saved, device.id);
      assert.deepEqual(topology.rendered[device.id], saved, device.id);
    }
    assert.ok(Number.isFinite(topology.after["new-endpoint"].x) && Number.isFinite(topology.after["new-endpoint"].y));
    for (const axis of ["x", "y"]) {
      assert.equal(topology.rendered["new-endpoint"][axis], Number(topology.after["new-endpoint"][axis].toPrecision(6)), `New node CSS ${axis} serialization`);
    }
    await page.waitForFunction(() => window.location.hash === "#topology" && Math.abs(document.getElementById("topologyShowcase").getBoundingClientRect().y) < 1);
    await page.screenshot({ path: join(output, "map-saved-refresh.png"), animations: "disabled" });
    topology.fit = await page.evaluate(() => {
      const stage = document.getElementById("showcaseMap").getBoundingClientRect();
      return [...document.querySelectorAll("[data-showcase-node]")].map((node) => {
        const rect = node.getBoundingClientRect();
        return { id: node.dataset.showcaseNode, fits: rect.left >= stage.left - 1 && rect.right <= stage.right + 1 && rect.top >= stage.top - 1 && rect.bottom <= stage.bottom + 1 };
      });
    });
    assert.deepEqual(topology.fit.filter((node) => !node.fits), []);
    topology.negativePan = await page.evaluate(() => {
      const api = window.frontendFixture;
      const node = document.querySelector('[data-showcase-node="smc"]');
      const position = api.appState.topologyPositions.smc;
      api.setShowcaseZoom(1);
      api.centerShowcaseOn({ x: position.x + node.offsetWidth / 2, y: position.y + node.offsetHeight / 2 });
      const stage = document.getElementById("showcaseMap").getBoundingClientRect();
      const rect = node.getBoundingClientRect();
      return { position: structuredClone(position), pan: structuredClone(api.appState.topologyPan),
        fits: rect.left >= stage.left - 1 && rect.right <= stage.right + 1 && rect.top >= stage.top - 1 && rect.bottom <= stage.bottom + 1 };
    });
    assert.deepEqual(topology.negativePan.position, { x: -600, y: -400 });
    assert.ok(topology.negativePan.pan.x > 0 && topology.negativePan.pan.y > 0);
    assert.equal(topology.negativePan.fits, true);
    await page.screenshot({ path: join(output, "map-negative-pan.png"), animations: "disabled" });
    const mapCenter = () => page.evaluate(() => {
      const stage = document.getElementById("showcaseMap");
      const plane = document.getElementById("showcaseMapPlane");
      const transform = new DOMMatrixReadOnly(getComputedStyle(plane).transform);
      return {
        scale: transform.a,
        x: (stage.clientWidth / 2 - transform.e) / transform.a,
        y: (stage.clientHeight / 2 - transform.f) / transform.d
      };
    });
    const beforeZoom = await mapCenter();
    await page.locator("#showcaseZoomIn").click();
    const zoomedIn = await mapCenter();
    assert.ok(zoomedIn.scale > beforeZoom.scale);
    await page.locator("#showcaseZoomOut").click();
    const afterZoom = await mapCenter();
    assert.equal(afterZoom.scale, beforeZoom.scale);
    for (const center of [zoomedIn, afterZoom]) {
      assert.ok(Math.hypot(center.x - beforeZoom.x, center.y - beforeZoom.y) * center.scale < 1, "The logical map point stays under the center");
    }
    topology.zoom = { beforeZoom, zoomedIn, afterZoom };
    topology.reset = await page.evaluate(() => {
      const api = window.frontendFixture;
      api.renderShowcaseTopology({ resetLayout: true });
      api.cancelLayoutSave();
      return structuredClone(api.appState.topologyPositions);
    });
    for (const [id, position] of Object.entries(topology.before)) assert.notDeepEqual(topology.reset[id], position, id);
    assert.deepEqual(pageErrors, []);
    writeFileSync(join(output, "proof.json"), JSON.stringify({ interaction, viewports, topology, pageErrors }, null, 2));
    t.diagnostic(`Browser screenshots and proof: ${output}`);
  } finally {
    await browser.close();
  }
});
