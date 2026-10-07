import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../web/app.js", import.meta.url), "utf8");
const html = readFileSync(new URL("../web/index.html", import.meta.url), "utf8");
const definitions = source.slice(source.indexOf("const TOPOLOGY_LAYOUT_VERSION"), source.lastIndexOf("\nselectPatternBreakImage();"));

function harness() {
  const elements = new Map();
  const document = {
    activeElement: null,
    getElementById: (id) => elements.get(id) || null,
    querySelector: () => null
  };
  class Element {
    constructor(selector = "", tagName = "DIV") {
      this.selector = selector;
      this.tagName = tagName;
      this.children = [];
      this.dataset = {};
      this.parent = null;
      this.style = {};
      this.scrollTop = 0;
      this.scrollLeft = 0;
      this.value = "";
      this.defaultValue = "";
      this._html = "";
      this.writes = 0;
      this.classList = { toggle() {}, add() {}, remove() {} };
    }
    get innerHTML() { return this._html; }
    set innerHTML(value) { this._html = value; this.writes++; }
    get isConnected() { return this.connected || Boolean(this.parent?.isConnected); }
    contains(element) { return Boolean(element) && (this === element || this.children.some((child) => child.contains(element))); }
    querySelectorAll(selector) {
      const matches = (node) => selector === "input, textarea, select"
        ? ["INPUT", "TEXTAREA", "SELECT"].includes(node.tagName)
        : node.selector === selector;
      return this.children.flatMap((node) => [...(matches(node) ? [node] : []), ...node.querySelectorAll(selector)]);
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    append(...nodes) { for (const node of nodes) this.insertBefore(node, null); }
    insertBefore(node, before) {
      node.remove();
      const index = before ? this.children.indexOf(before) : this.children.length;
      this.children.splice(index, 0, node);
      node.parent = this;
    }
    remove() {
      if (!this.parent) return;
      if (this.contains(document.activeElement)) document.activeElement = null;
      this.parent.children.splice(this.parent.children.indexOf(this), 1);
      this.parent = null;
    }
    replaceWith(node) { const parent = this.parent; parent.insertBefore(node, this); this.remove(); }
    focus() { document.activeElement = this; }
    setSelectionRange(start, end, direction) { this.selectionStart = start; this.selectionEnd = end; this.selectionDirection = direction; }
  }
  const context = vm.createContext({
    window: { matchMedia: () => ({ matches: false }), localStorage: { getItem: () => null } },
    document,
    PresentationScroll: class {},
    getComputedStyle: () => ({ columnGap: "90px" })
  });
  vm.runInContext(definitions, context);
  const state = vm.runInContext("appState", context);
  function card(id, index = 0, version = "old", withForm = true) {
    const node = new Element("[data-device-card]", "ARTICLE");
    node.dataset = { deviceCardId: id, deviceIndex: String(index) };
    const head = new Element(".device-card-head");
    const scroll = new Element(".device-card-scroll");
    const facts = new Element(".device-facts");
    const list = new Element(".device-interface-list");
    const foot = new Element(".device-card-foot");
    [head, facts, list, foot].forEach((part) => { part._html = version; });
    scroll.append(facts);
    let form, input, submit;
    if (withForm) {
      form = new Element("[data-mac-label-form]", "FORM");
      form.dataset = { labelTarget: "mac", mac: "aa:bb:cc:dd:ee:ff" };
      form._html = version;
      input = new Element("input", "INPUT");
      input.value = input.defaultValue = "Saved name";
      submit = new Element("button[type='submit']", "BUTTON");
      submit.disabled = false;
      form.append(input, submit);
      scroll.append(form);
    }
    scroll.append(list);
    node.append(head, scroll, foot);
    return { node, head, scroll, facts, list, foot, form, input, submit };
  }
  const track = new Element();
  track.connected = true;
  elements.set("devicesTrack", track);
  return { context, state, document, Element, card, track, elements };
}

test("search button precedes the view toggle and exposes an accessible search field", () => {
  assert.ok(html.indexOf('id="devicesSearchButton"') < html.indexOf('id="devicesCarouselViewButton"'));
  assert.match(html, /aria-label="Search devices"[^>]*aria-expanded="false"[^>]*aria-controls="devicesSearchPanel"/);
  assert.match(html, /id="devicesSearchPanel" role="search" hidden/);
  assert.match(html, /id="devicesSearchInput" type="search"/);
  assert.match(html, /id="devicesSearchCount" role="status" aria-live="polite"/);
  assert.doesNotMatch(source.slice(source.indexOf("function renderPresentationDevices()"), source.indexOf("function updateMonitorViewControls()")), /track\.innerHTML\s*=/);
});

test("search matches names, IPs, vendors and normalized MACs without altering inventory", () => {
  const h = harness();
  h.state.snapshot.devices = [
    { id: "switch", name: "Rack201", ip: "192.168.100.102", vendor: "FS", interfaces: [] },
    { id: "endpoint", name: "QLab B", asset_mac: "9c:76:0e:7c:ef:f6", interfaces: [] },
    { id: "segment", name: "Shared segment", observed_macs: ["7c:2e:0d:09:f5:c4"], interfaces: [] }
  ];
  const find = (query) => { h.state.monitorSearchQuery = query; return Array.from(h.context.getMonitorDevices(), (device) => device.id); };
  assert.deepEqual(find(" rACK201 "), ["switch"]);
  assert.deepEqual(find("100.102"), ["switch"]);
  assert.deepEqual(find("fs"), ["switch"]);
  assert.deepEqual(find("9C760E7CEFF6"), ["endpoint"]);
  assert.deepEqual(find("9c-76-0e"), ["endpoint"]);
  assert.deepEqual(find("7c2e0d"), ["segment"]);
  assert.deepEqual(find("no match"), []);
  assert.equal(find("").length, 3);
  assert.equal(h.state.snapshot.devices.length, 3);
});

test("carousel navigation uses filtered indices and map navigation clears the filter", () => {
  const h = harness();
  h.state.snapshot.devices = [{ id: "unrelated", name: "Printer" }, { id: "a", name: "Rack A" }, { id: "b", name: "Rack B" }];
  h.state.monitorSearchQuery = "rack";
  vm.runInContext("updateDeviceCarousel = () => {}; renderPresentationDevices = () => {}; switchView = () => {};", h.context);
  h.context.setSelectedDeviceIndex(1);
  assert.equal(h.state.selectedDeviceId, "b");
  h.context.setSelectedDeviceIndex(20);
  assert.equal(h.state.selectedDeviceId, "b");
  h.context.setSelectedDeviceIndex(-1);
  assert.equal(h.state.selectedDeviceId, "a");
  h.context.openMonitorForDevice("unrelated");
  assert.equal(h.state.monitorSearchQuery, "");
  assert.equal(h.state.selectedDeviceId, "unrelated");
});

test("unchanged refresh keeps the same cards, scrollers and form nodes", () => {
  const h = harness();
  const old = h.card("a");
  old.scroll.scrollTop = 380;
  old.scroll.scrollLeft = 12;
  h.track.append(old.node);
  h.context.reconcileMonitorCards(h.track, [h.card("a").node]);
  assert.equal(h.track.children[0], old.node);
  assert.equal(old.node.querySelector(".device-card-scroll"), old.scroll);
  assert.equal(old.node.querySelector("[data-mac-label-form]"), old.form);
  assert.equal(old.scroll.scrollTop, 380);
  assert.equal(old.scroll.scrollLeft, 12);
  assert.equal(old.head.writes + old.facts.writes + old.list.writes + old.foot.writes, 0);
});

test("live counters refresh without discarding a blurred, unsaved draft or its scroll", () => {
  const h = harness();
  const old = h.card("a");
  old.input.value = "Unsaved asset name";
  old.scroll.scrollTop = 510;
  h.track.append(old.node);
  h.context.reconcileMonitorCards(h.track, [h.card("a", 0, "new counters").node]);
  assert.equal(old.facts.innerHTML, "new counters");
  assert.equal(old.list.innerHTML, "new counters");
  assert.equal(old.scroll.scrollTop, 510);
  assert.equal(old.node.querySelector("[data-mac-label-form]"), old.form);
  assert.equal(old.input.value, "Unsaved asset name");
});

test("focused text, cursor selection and card identity survive inventory reordering", () => {
  const h = harness();
  const a = h.card("a"), b = h.card("b", 1);
  h.track.append(a.node, b.node);
  b.input.focus();
  b.input.setSelectionRange(2, 5, "backward");
  h.context.reconcileMonitorCards(h.track, [h.card("b", 0, "new").node, h.card("a", 1).node]);
  assert.equal(h.track.children[0], b.node);
  assert.equal(h.document.activeElement, b.input);
  assert.deepEqual([b.input.selectionStart, b.input.selectionEnd, b.input.selectionDirection], [2, 5, "backward"]);
  assert.equal(b.node.dataset.deviceIndex, "0");
});

test("saving forms and changed MAC selections are protected, pristine forms can update", () => {
  const h = harness();
  const old = h.card("a");
  old.submit.disabled = true;
  h.context.patchMonitorCard(old.node, h.card("a", 0, "server changes").node);
  assert.equal(old.node.querySelector("[data-mac-label-form]"), old.form);
  old.submit.disabled = false;
  const select = new h.Element("select", "SELECT");
  select.options = [{ value: "first", defaultSelected: true }, { value: "second", defaultSelected: false }];
  select.value = "second";
  old.form.append(select);
  assert.equal(h.context.preserveMonitorForm(old.form), true);
  select.value = "first";
  assert.equal(h.context.preserveMonitorForm(old.form), false);
  const fresh = h.card("a", 0, "server changes");
  h.context.patchMonitorCard(old.node, fresh.node);
  assert.equal(old.node.querySelector("[data-mac-label-form]"), fresh.form);
});

test("reconciliation adds and removes devices without duplicating surviving cards", () => {
  const h = harness();
  const a = h.card("a"), b = h.card("b", 1), c = h.card("c", 1);
  h.track.append(a.node, b.node);
  h.context.reconcileMonitorCards(h.track, [h.card("a").node, c.node]);
  assert.deepEqual(h.track.children, [a.node, c.node]);
  assert.equal(b.node.isConnected, false);
  h.context.reconcileMonitorCards(h.track, [h.card("a").node, h.card("c", 1).node]);
  assert.deepEqual(h.track.children, [a.node, c.node]);
});

test("empty-state text updates when a search changes without replacing the placeholder", () => {
  const h = harness();
  const old = h.card("", 0, "", false);
  old.node._html = "old search";
  h.track.append(old.node);
  const fresh = h.card("", 0, "", false);
  fresh.node._html = "new search";
  h.context.reconcileMonitorCards(h.track, [fresh.node]);
  assert.equal(h.track.children[0], old.node);
  assert.equal(old.node.innerHTML, "new search");
});
