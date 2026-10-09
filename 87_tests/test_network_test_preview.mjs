import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const html = readFileSync(new URL("../watch_me/previews/network-test.html", import.meta.url), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function harness() {
  const elements = new Map(), intervals = new Map();
  let activeElement, now = 0;
  class Element {
    constructor(id = "") {
      this.id = id;
      this.value = "";
      this.textContent = "";
      this.children = [];
      this.attributes = {};
      this.dataset = {};
      this.listeners = {};
      this.hidden = false;
      this.disabled = false;
      this.validityMessage = "";
      this.style = {setProperty() {}};
      this.classes = new Set();
      this.classList = {
        add: name => this.classes.add(name), remove: name => this.classes.delete(name),
        toggle: (name, enabled) => enabled ? this.classes.add(name) : this.classes.delete(name)
      };
    }
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === "id") { this.id = value; elements.set(value, this); }
    }
    getAttribute(name) { return this.attributes[name] ?? null; }
    removeAttribute(name) { delete this.attributes[name]; }
    addEventListener(name, listener) { (this.listeners[name] ??= []).push(listener); }
    fire(name, details = {}) {
      const event = {target: this, preventDefault() { this.prevented = true; }, ...details};
      (this.listeners[name] || []).forEach(listener => listener(event));
      return event;
    }
    click() { this.fire("click"); }
    focus() { if (activeElement !== this) { activeElement = this; this.fire("focus"); } }
    append(...children) { children.forEach(child => { child.parent = this; this.children.push(child); }); }
    prepend(child) { child.parent = this; this.children.unshift(child); }
    replaceChildren(...children) { this.children = []; this.append(...children); }
    replaceWith(node) { if (node.id) elements.set(node.id, node); }
    querySelector(selector) { return this.children.find(child => selector === "." + child.className) ?? null; }
    contains(node) { return this === node || this.children.some(child => child === node || child.contains?.(node)); }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this); }
    getBoundingClientRect() { return {width: 700, height: 200, left: 0, top: 0}; }
    setCustomValidity(message) { this.validityMessage = message; }
    reportValidity() { return !this.validityMessage; }
  }
  const get = id => { if (!elements.has(id)) elements.set(id, new Element(id)); return elements.get(id); };
  [...html.matchAll(/\bid="([^"]+)"/g)].forEach(match => get(match[1]));
  for (const [id, value] of Object.entries({source: "Mac watch.me", target: "QLab B", port: "5201", duration: "10", rate: "50"})) get(id).value = value;
  get("sourceOptions").hidden = get("targetOptions").hidden = true;
  const protocol = {value: "TCP"}, direction = {value: "send"};
  const context = vm.createContext({
    Intl, Number, Blob, console,
    URL: {createObjectURL: () => "blob:preview", revokeObjectURL() {}},
    performance: {now: () => now},
    setInterval: callback => { intervals.set(1, callback); return 1; },
    clearInterval: id => intervals.delete(id), setTimeout() {},
    window: {addEventListener() {}}, ResizeObserver: class { observe() {} },
    document: {
      getElementById: get, createElement: () => new Element(), createElementNS: () => new Element(),
      createTextNode: text => ({textContent: text}), addEventListener() {},
      querySelectorAll: () => [],
      querySelector: selector => selector.includes("protocol") ? protocol : direction
    }
  });
  vm.runInContext(script, context);
  return {context, get, intervals, protocol, direction, read: expression => vm.runInContext(expression, context), advance: value => { now = value; }};
}

test("full-page English preview has no laptop, redundant headings or duplicate host fields", () => {
  new vm.Script(script);
  assert.match(html, /<html lang="en">/);
  assert.doesNotMatch(html, /macbook|screen-scroll|page-head|class="brand"|<h1/);
  const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]);
  assert.equal(ids.length, new Set(ids).size);
  const form = html.match(/<form[^>]*>([\s\S]*?)<\/form>/)[1];
  assert.doesNotMatch(form, /name="source"|name="target"|manualTarget/);
  assert.match(html, /id="source"[^>]*form="testForm"[^>]*role="combobox"/);
  assert.match(html, /id="target"[^>]*form="testForm"[^>]*role="combobox"/);
  assert.match(html, /connect-src 'none'/);
  assert.doesNotMatch(script, /fetch\(|XMLHttpRequest|WebSocket/);
  assert.doesNotMatch(html, /Simulazione|misurazione|invio|limite |intervalli|it-IT/);
});

test("host names and manual IPv4 addresses resolve without accepting malformed addresses", () => {
  const h = harness();
  assert.equal(h.context.resolveHost(" qlab b ").ip, "192.168.0.8");
  assert.equal(h.context.resolveHost("192.168.0.242").name, "Mac watch.me");
  assert.equal(h.context.resolveHost("192.168.1.17").name, "192.168.1.17");
  assert.equal(h.context.resolveHost("192.168.000.008").name, "QLab B");
  for (const value of ["", "unknown", "999.168.0.8", "192.168.0", "192.168.0.8.2", "192.168.0.-1", "192.168.0.1a", "::1"]) assert.equal(h.context.resolveHost(value), null, value);
});

test("menus support keyboard selection, manual entry and Escape", () => {
  const h = harness(), input = h.get("source"), menu = h.get("sourceOptions");
  input.focus();
  assert.equal(input.getAttribute("aria-expanded"), "true");
  input.fire("keydown", {key: "ArrowDown"});
  input.fire("keydown", {key: "ArrowDown"});
  assert.equal(input.getAttribute("aria-activedescendant"), "sourceOption1");
  assert.equal(input.fire("keydown", {key: "Enter"}).prevented, true);
  assert.equal(input.value, "QLab B");
  assert.equal(menu.hidden, true);
  h.get("sourceToggle").click();
  menu.children.at(-1).click();
  assert.equal(input.value, "");
  input.value = "192.168.1.17";
  input.fire("input");
  assert.equal(menu.children.at(-1).children[0].textContent, "Use 192.168.1.17");
  input.fire("keydown", {key: "Escape"});
  assert.equal(menu.hidden, true);
  assert.equal(input.getAttribute("aria-activedescendant"), null);
  assert.equal(input.value, "192.168.1.17");
});

test("manual source and destination drive the simulation and stay disabled until stop", () => {
  const h = harness();
  h.get("source").value = "192.168.1.17";
  h.get("target").value = "192.168.1.18";
  h.get("testForm").fire("submit");
  assert.equal(h.read("result.source"), "192.168.1.17");
  assert.equal(h.read("result.target"), "192.168.1.18");
  assert.equal(h.read("result.origin"), "simulated");
  assert.equal(h.get("source").disabled, true);
  assert.equal(h.get("targetToggle").disabled, true);
  assert.equal(h.get("testSettings").disabled, true);
  h.get("testForm").fire("submit");
  assert.equal(h.get("source").disabled, false);
  assert.equal(h.get("targetToggle").disabled, false);
  assert.equal(h.get("testSettings").disabled, false);
  assert.equal(h.read("result.stopped"), true);
  assert.equal(h.intervals.size, 0);
  assert.equal(h.get("historyCount").textContent, "1 measurement · 1 simulation");
});

test("invalid hosts, same-host tests and invalid ports cannot start", () => {
  for (const [id, value, message] of [["source", "bad", "valid IPv4"], ["target", "999.0.0.1", "valid IPv4"], ["target", "192.168.0.242", "different"], ["port", "65536", "between 1 and 65535"], ["port", "0", "between 1 and 65535"]]) {
    const h = harness();
    h.get(id).value = value;
    h.get("testForm").fire("submit");
    assert.match(h.get(id).validityMessage, new RegExp(message));
    assert.equal(h.intervals.size, 0);
    assert.equal(h.read("result.origin"), "measured");
  }
});

test("measured fixture remains unchanged, numbers are English and history restores the hosts", () => {
  const h = harness();
  assert.equal(h.get("currentRate").textContent, "49.99");
  assert.equal(h.get("receivedBytes").textContent, "62.5");
  assert.equal(h.read("realTest.bytes"), 62521344);
  assert.equal(h.read("realTest.retransmits"), 1);
  h.get("testForm").fire("submit");
  h.advance(10000);
  h.context.updateSimulation();
  assert.equal(h.read("result.stopped"), false);
  assert.equal(h.intervals.size, 0);
  h.get("source").value = "192.168.1.17";
  h.get("target").value = "192.168.1.18";
  h.get("showRealTest").click();
  assert.equal(h.get("source").value, "Mac watch.me");
  assert.equal(h.get("target").value, "QLab B");
  assert.equal(h.read("result.origin"), "measured");
  assert.equal(h.read("realTest.samples.length"), 10);
  assert.match(h.get("footerMeta").textContent, /End-to-end measurement/);
});
