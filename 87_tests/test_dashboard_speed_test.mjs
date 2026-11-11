import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const html = read("../web/index.html");
const css = read("../web/styles.css");
const source = read("../web/app.js");
const preview = read("../watch_me/previews/network-test.html");
const previewScript = read("../watch_me/previews/network-test.js");
const dialogHelpers = source.slice(source.indexOf("let speedTestReturnFocus = null;"), source.indexOf("function setClearAllConfirmationOpen("));
const origin = "http://127.0.0.1:5173";

function eventTarget() {
  const listeners = new Map();
  return {
    addEventListener(type, listener) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(listener);
    },
    fire(type, details = {}) {
      const event = {
        target: this, defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        ...details
      };
      for (const listener of listeners.get(type) || []) listener(event);
      return event;
    }
  };
}

function domHarness() {
  const elements = new Map();
  const document = { ...eventTarget(), activeElement: null };
  class Element {
    constructor(id = "") {
      Object.assign(this, eventTarget());
      this.id = id;
      this.children = [];
      this.attributes = {};
      this.dataset = {};
      this.value = "";
      this.style = { setProperty() {} };
      this.classes = new Set();
      this.classList = {
        add: (...names) => names.forEach((name) => this.classes.add(name)),
        remove: (...names) => names.forEach((name) => this.classes.delete(name)),
        contains: (name) => this.classes.has(name),
        toggle: (name, enabled) => enabled ? this.classes.add(name) : this.classes.delete(name)
      };
      this.hidden = false;
      this.isConnected = true;
    }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) { return this.attributes[name] ?? null; }
    removeAttribute(name) { delete this.attributes[name]; }
    set src(value) { this.setAttribute("src", value); }
    get src() { return this.getAttribute("src"); }
    click() { this.fire("click"); }
    focus() {
      if (document.activeElement === this) return;
      document.activeElement = this;
      this.fire("focus");
    }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    replaceWith(node) { elements.set(this.id, node); }
    querySelector() { return null; }
    contains(node) { return this === node || this.children.some((child) => child === node || child.contains?.(node)); }
    setCustomValidity() {}
    getBoundingClientRect() { return { width: 700, height: 200, left: 40, right: 740, top: 40, bottom: 240 }; }
  }
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  };
  Object.assign(document, {
    body: new Element(), getElementById: get,
    createElement: () => new Element(), createElementNS: () => new Element(),
    createTextNode: (textContent) => ({ textContent }), querySelectorAll: () => []
  });
  return { document, get, elements };
}

function dialogHarness() {
  const h = domHarness();
  const window = { ...eventTarget(), location: { origin } };
  const modal = h.get("speedTestModal"), frame = h.get("speedTestFrame");
  const button = h.get("presentationSpeedTestButton"), close = h.get("speedTestClose");
  frame.dataset.src = "/preview/network-test?embedded=1";
  frame.contentWindow = {};
  modal.open = false;
  const closeEvents = [];
  const flushCloseEvents = () => { while (closeEvents.length) closeEvents.shift()(); };
  let opens = 0, closes = 0, scrollCancellations = 0;
  modal.showModal = () => { modal.open = true; opens++; close.focus(); };
  modal.close = () => { modal.open = false; closes++; closeEvents.push(() => modal.fire("close")); };
  const context = vm.createContext({
    document: h.document, window,
    cancelPresentationScroll() { scrollCancellations++; }
  });
  vm.runInContext(dialogHelpers, context);
  context.bindSpeedTestDialog();
  return { ...h, window, context, modal, frame, button, close, flushCloseEvents, counts: () => ({ opens, closes, scrollCancellations }) };
}

function previewHarness(embedded) {
  const h = domHarness(), messages = [];
  const window = { ...eventTarget(), location: { origin } };
  window.parent = embedded ? { postMessage: (data, targetOrigin) => messages.push({ data, targetOrigin }) } : window;
  for (const [id, value] of Object.entries({ source: "Mac watch.me", target: "QLab B", port: "5201", duration: "10", rate: "50" })) h.get(id).value = value;
  h.get("sourceOptions").hidden = h.get("targetOptions").hidden = true;
  h.document.querySelector = (selector) => ({ value: selector.includes("protocol") ? "TCP" : "send" });
  const context = vm.createContext({
    document: h.document, window, Intl, Number, Blob,
    URL: { createObjectURL: () => "blob:preview", revokeObjectURL() {} },
    performance: { now: () => 0 }, setInterval() {}, clearInterval() {}, setTimeout() {},
    ResizeObserver: class { observe() {} }
  });
  const bootstrap = previewScript.slice(0, previewScript.indexOf("/*"));
  const resolve = previewScript.slice(previewScript.indexOf("function resolveHost("), previewScript.indexOf("function selection("));
  const picker = previewScript.slice(previewScript.indexOf("function bindTargetPicker("), previewScript.indexOf("const targetPicker="));
  vm.runInContext(bootstrap + '\nconst $=id=>document.getElementById(id); let selectedTarget=null; const hostCatalog=[{name:"QLab B",ip:"192.168.0.8"}]; function updateControls(){} function requestPathSoon(){}\n' + resolve + picker + '\nbindTargetPicker();', context);
  const keydown = (element, key = "Escape") => h.document.fire("keydown", element.fire("keydown", { key }));
  return { ...h, context, messages, keydown };
}

test("Speed test follows Clear All and shares the dashboard action style", () => {
  const actions = html.match(/<div class="dashboard-action-row"[^>]*>([\s\S]*?)<\/div>/)[1];
  const buttons = [...actions.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/g)];
  assert.deepEqual(buttons.map(([, attrs]) => attrs.match(/id="([^"]+)"/)[1]), [
    "presentationSetupButton", "presentationClearAllButton", "presentationSpeedTestButton"
  ]);
  for (const [, attrs] of buttons) assert.match(attrs, /class="[^"]*\bdashboard-action-button\b/);
  assert.match(buttons[2][1], /aria-haspopup="dialog"/);
  assert.match(buttons[2][1], /aria-controls="speedTestModal"/);
  assert.match(buttons[2][2], /Speed test/);
  assert.match(source, /function bindEvents\(\)\s*{\s*bindSpeedTestDialog\(\);/);
});

test("duplicate events aside is absent while the Event Stream detail remains", () => {
  assert.doesNotMatch(html, /<aside\b[^>]*class="[^"]*dashboard-live|id="presentationEventList"|Worker Events|Live Streams/);
  const dashboard = source.slice(source.indexOf("function renderPresentationDashboard()"), source.indexOf("function getDeviceSummary("));
  assert.doesNotMatch(dashboard, /eventsTarget|presentationEventList/);
  assert.match(dashboard, /title:\s*"Event<br>Stream"/);
  assert.match(dashboard, /detail:\s*renderDashboardEventDetail\(\)/);
  assert.match(source, /function renderDashboardEventDetail\(\)\s*{\s*const events = appState\.snapshot\.events/);
  assert.match(source, /class="dashboard-event-log"/);
});

test("native dialog contains a lazy same-origin preview and accessible close control", () => {
  const dialog = html.match(/<dialog\b([^>]*id="speedTestModal"[^>]*)>([\s\S]*?)<\/dialog>/);
  assert.ok(dialog);
  assert.match(dialog[1], /aria-label="Speed test"/);
  assert.doesNotMatch(dialog[1], /\bopen(?:\s|=|$)/);
  assert.match(dialog[2], /<button\b[^>]*id="speedTestClose"[^>]*aria-label="Close speed test"[^>]*autofocus/);
  const frame = dialog[2].match(/<iframe\b([^>]*)><\/iframe>/)[1];
  assert.match(frame, /id="speedTestFrame"/);
  assert.match(frame, /title="Network speed test"/);
  assert.match(frame, /data-src="\/preview\/network-test\?embedded=1"/);
  assert.doesNotMatch(frame, /\ssrc=/);
});

test("dialog preserves a square 40px outer frame with 8px corners", () => {
  const rule = css.match(/\.speed-test-modal\s*{([^}]+)}/)[1];
  for (const declaration of [
    /position:\s*fixed;/, /inset:\s*40px;/, /width:\s*calc\(100% - 80px\);/,
    /height:\s*calc\(100dvh - 80px\);/, /margin:\s*0;/, /padding:\s*0;/,
    /max-width:\s*none;/, /max-height:\s*none;/, /border-radius:\s*8px;/, /overflow:\s*hidden;/
  ]) assert.match(rule, declaration);
  assert.match(css, /\.speed-test-modal::backdrop\s*{\s*background:\s*transparent;/);
  assert.match(css, /body\.speed-test-open\s*{\s*overflow:\s*hidden;/);
  const frame = css.match(/\.speed-test-frame\s*{([^}]+)}/)[1];
  assert.match(frame, /width:\s*100%;/);
  assert.match(frame, /height:\s*100%;/);
  assert.match(frame, /border:\s*0;/);
});

test("opening and closing the native dialog clears the iframe and restores focus", () => {
  const h = dialogHarness();
  h.button.focus();
  h.button.click();
  h.context.setSpeedTestOpen(true);
  assert.equal(h.modal.open, true);
  assert.equal(h.frame.src, h.frame.dataset.src);
  assert.equal(h.document.body.classList.contains("speed-test-open"), true);
  assert.deepEqual(h.counts(), { opens: 1, closes: 0, scrollCancellations: 1 });
  h.close.click();
  assert.equal(h.modal.open, false);
  h.flushCloseEvents();
  assert.equal(h.frame.getAttribute("src"), null);
  assert.equal(h.document.body.classList.contains("speed-test-open"), false);
  assert.equal(h.document.activeElement, h.button);
  h.context.setSpeedTestOpen(false);
  assert.equal(h.counts().closes, 1);
});

test("native cancel and close events both run dialog cleanup", () => {
  for (const type of ["cancel", "close"]) {
    const h = dialogHarness();
    h.button.focus();
    h.button.click();
    if (type === "cancel") assert.equal(h.modal.fire("cancel").defaultPrevented, true);
    else h.modal.close();
    h.flushCloseEvents();
    assert.equal(h.modal.open, false);
    assert.equal(h.frame.src, null);
    assert.equal(h.document.body.classList.contains("speed-test-open"), false);
    assert.equal(h.document.activeElement, h.button);
  }
});

test("only close messages from the same-origin preview window can close the dialog", () => {
  const h = dialogHarness();
  h.button.focus();
  h.button.click();
  const valid = { origin, source: h.frame.contentWindow, data: { type: "watch.me:speed-test-close" } };
  for (const invalid of [
    { ...valid, origin: "https://untrusted.example" }, { ...valid, source: {} },
    { ...valid, data: { type: "other" } }, { ...valid, data: null }
  ]) {
    h.window.fire("message", invalid);
    assert.equal(h.modal.open, true);
  }
  h.window.fire("message", valid);
  assert.equal(h.modal.open, false);
  h.flushCloseEvents();
  assert.equal(h.frame.src, null);
  assert.equal(h.document.activeElement, h.button);
});

test("backdrop clicks close the dialog but clicks within its frame do not", () => {
  const h = dialogHarness();
  h.button.click();
  h.modal.fire("click", { clientX: 100, clientY: 100 });
  assert.equal(h.modal.open, true);
  h.modal.fire("click", { target: h.frame, clientX: 0, clientY: 0 });
  assert.equal(h.modal.open, true);
  h.modal.fire("click", { clientX: 20, clientY: 20 });
  assert.equal(h.modal.open, false);
  h.flushCloseEvents();
});

test("a queued close event cannot unload a rapidly reopened preview", () => {
  const h = dialogHarness();
  h.button.focus();
  h.button.click();
  h.close.click();
  h.context.setSpeedTestOpen(true);
  h.flushCloseEvents();
  assert.equal(h.modal.open, true);
  assert.equal(h.frame.src, h.frame.dataset.src);
  assert.equal(h.document.body.classList.contains("speed-test-open"), true);
  assert.equal(h.document.activeElement, h.close);
  h.close.click();
  h.flushCloseEvents();
  assert.equal(h.frame.src, null);
  assert.equal(h.document.body.classList.contains("speed-test-open"), false);
});

test("embedded preview hides only its navigation and reserves close-button clearance", () => {
  assert.equal([...preview.matchAll(/<script\b/g)].length, 1);
  assert.match(preview, /src="\/assets\/network-test\.js/);
  assert.match(preview, /body\.is-embedded \.topbar\s*{\s*display:\s*none;/);
  assert.match(preview, /body\.is-embedded main\s*{\s*padding-top:\s*56px;/);
  const standalone = previewHarness(false), embedded = previewHarness(true);
  assert.equal(standalone.document.body.classList.contains("is-embedded"), false);
  assert.equal(embedded.document.body.classList.contains("is-embedded"), true);
  standalone.document.fire("keydown", { key: "Escape" });
  assert.equal(standalone.messages.length, 0);
  assert.equal(embedded.context.resolveHost("QLab B").ip, "192.168.0.8");
  assert.doesNotMatch(previewScript, /const realTest|updateSimulation/);
  assert.match(preview, /<select id="source"[^>]*disabled/);
});

test("first Escape closes an open combobox, second Escape requests parent closure", () => {
  for (const id of ["target"]) {
    const h = previewHarness(true), input = h.get(id), menu = h.get(id + "Options");
    input.focus();
    assert.equal(menu.hidden, false);
    assert.equal(h.keydown(input).defaultPrevented, true);
    assert.equal(menu.hidden, true);
    assert.equal(h.messages.length, 0);
    h.keydown(input);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].data.type, "watch.me:speed-test-close");
    assert.equal(h.messages[0].targetOrigin, origin);
  }
});

test("embedded Escape handler ignores consumed Escape and unrelated keys", () => {
  const h = previewHarness(true);
  h.document.fire("keydown", { key: "Escape", defaultPrevented: true });
  h.document.fire("keydown", { key: "Enter" });
  assert.equal(h.messages.length, 0);
  assert.equal(h.document.fire("keydown", { key: "Escape" }).defaultPrevented, true);
  assert.equal(h.messages.length, 1);
});
