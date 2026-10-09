import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../web/app.js", import.meta.url), "utf8");
const helper = source.slice(source.indexOf("function readBrandedPreference"), source.indexOf("const appState"));

function storage(entries) {
  const values = new Map(Object.entries(entries));
  return {
    values,
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key)
  };
}

test("branding migrates old map and view preferences without resetting them", () => {
  const localStorage = storage({ "netwatch.topologyLayoutVersion": "organic-seed-zones-v7", "netwatch.monitorViewMode": "grid" });
  const context = vm.createContext({ window: { localStorage } });
  vm.runInContext(helper, context);
  for (const suffix of ["topologyLayoutVersion", "monitorViewMode"]) {
    const value = context.readBrandedPreference("localStorage", `watch.me.${suffix}`, `netwatch.${suffix}`);
    assert.equal(value, localStorage.values.get(`watch.me.${suffix}`));
    assert.equal(localStorage.values.has(`netwatch.${suffix}`), false);
  }
  assert.equal(localStorage.values.get("watch.me.monitorViewMode"), "grid");
});

test("existing watch.me preference takes precedence over legacy value", () => {
  const localStorage = storage({ "watch.me.monitorViewMode": "carousel", "netwatch.monitorViewMode": "grid" });
  const context = vm.createContext({ window: { localStorage } });
  vm.runInContext(helper, context);
  assert.equal(context.readBrandedPreference("localStorage", "watch.me.monitorViewMode", "netwatch.monitorViewMode"), "carousel");
});

test("branding tolerates browsers with unavailable storage", () => {
  const context = vm.createContext({ window: { get localStorage() { throw new Error("denied"); } } });
  vm.runInContext(helper, context);
  assert.equal(context.readBrandedPreference("localStorage", "watch.me.monitorViewMode", "netwatch.monitorViewMode"), null);
});

test("pattern preference migrates within session storage", () => {
  const sessionStorage = storage({ "netwatch-pattern-break-image": "sarah-morris-3.png" });
  const context = vm.createContext({ window: { sessionStorage } });
  vm.runInContext(helper, context);
  assert.equal(context.readBrandedPreference("sessionStorage", "watch.me-pattern-break-image", "netwatch-pattern-break-image"), "sarah-morris-3.png");
  assert.equal(sessionStorage.values.has("netwatch-pattern-break-image"), false);
});

for (const method of ["setItem", "removeItem"]) {
  test(`readable preferences survive ${method} failures`, () => {
    const localStorage = storage({ "netwatch.topologyLayoutVersion": "organic-seed-zones-v7", "netwatch.monitorViewMode": "grid" });
    localStorage[method] = () => { throw new Error("storage write denied"); };
    const context = vm.createContext({ window: { localStorage } });
    vm.runInContext(helper, context);
    assert.equal(context.readBrandedPreference("localStorage", "watch.me.topologyLayoutVersion", "netwatch.topologyLayoutVersion"), "organic-seed-zones-v7");
    assert.equal(context.readBrandedPreference("localStorage", "watch.me.monitorViewMode", "netwatch.monitorViewMode"), "grid");
  });
}
