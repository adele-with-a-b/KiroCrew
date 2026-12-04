"use strict";

/**
 * The pet takes the window host's read of `/api/apps` (../../app-list-feed.js).
 *
 * index.js requires Electron at load, so the wiring is pinned on its source, and the
 * two pieces that decide behaviour are sliced out and run in a VM, as
 * probeBackoff.test.js does: the one mapping both reads go through, and the
 * scheduler a pushed change resets. The feed itself, and the same wiring driven end
 * to end with the companion, are in ../../test/app-list-feed.test.js.
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { MOCHI_APP, localMochiState } = require("../instanceGate");

const MAIN = fs.readFileSync(path.join(__dirname, "..", "index.js"), "utf8");

function body(marker) {
  const start = MAIN.indexOf(marker);
  assert.ok(start !== -1, `${marker} must remain in index.js`);
  return MAIN.slice(start, MAIN.indexOf("\n}", start) + 2);
}

const flush = async () => {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

test("the pet takes the host's answer before it would ask the gateway itself", () => {
  const probe = body("async function mochiEnabledState(");
  const look = probe.indexOf("appListLook.look()");
  assert.ok(look !== -1, "the probe must look at the host's read");
  assert.ok(look < probe.indexOf("gatewayToken()"), "the look comes before any credential is resolved");
  assert.ok(look < probe.indexOf("http.request("), "and before any request");
  assert.match(probe, /if \(shared\) return mochiStateOf\(shared\.status, shared\.body\);/);
  assert.match(probe, /resolve\(mochiStateOf\(res\.statusCode\)\)/, "its own refusal or error reads the same way");
  assert.match(probe, /resolve\(mochiStateOf\(200, payload\)\)/, "and so does its own list");
});

test("an answer that says something new for the pet reconciles it at once", () => {
  const init = body("function initMochi(");
  assert.match(init, /appListLook = deps\.appListFeed \? deps\.appListFeed\.consumer\(\{/);
  assert.match(init, /const state = mochiStateOf\(answer\.status, answer\.body\);/);
  assert.match(init, /return state === "unknown" \? null : state;/, "no answer is not a change");
  assert.match(
    init,
    /onChange: \(\) => \{ reconcileMochiAfterCurrent\(\)\.catch\(\(\) => \{\}\); \}/,
    "a run that STARTS after any in flight, so it reads this answer",
  );
  assert.ok(init.indexOf("appListLook =") < init.indexOf("startMochiWatcher();"), "wired before the first tick");
});

test("the host's answer and the pet's own read map to the same state", () => {
  const logs = [];
  const mochiStateOf = vm.runInNewContext(`${body("function mochiStateOf(")}\nmochiStateOf`, {
    probeLog: (line) => logs.push(line),
    localMochiState,
    MOCHI_APP,
  });
  const row = (enabled, manifest = { name: "mochi" }) => ({ name: "mochi", enabled, manifest });
  assert.equal(mochiStateOf(200, [row(true)]), "enabled");
  assert.equal(mochiStateOf(200, { apps: [row(false)] }), "disabled");
  assert.equal(mochiStateOf(200, []), "disabled", "answered, and not installed");
  assert.equal(mochiStateOf(200, [row(true, { name: "mochi", desktop: { windows: [] } })]), "hosted");
  assert.equal(mochiStateOf(200, null), "unknown", "a body it cannot read");
  assert.equal(mochiStateOf(500), "unknown");
  assert.equal(mochiStateOf(null), "unknown", "no response");
  assert.ok(logs.includes("/api/apps returned HTTP 500"));
  assert.ok(!logs.some((line) => line.includes("HTTP null")), "no response is not logged as a status");
});

test("a cadence reset during a running tick leaves one timer chain, not two", async () => {
  // A pushed change runs reconcileMochiAfterCurrent, which resets the cadence; one
  // that lands while a tick runs must not start a second chain beside the tick's.
  const start = MAIN.indexOf("  let reconcileDelay = MOCHI_PET_RECONCILE_MS;");
  const end = MAIN.indexOf("  runReconcileTick();\n", start);
  assert.ok(start !== -1 && end > start, "the scheduler must remain sliceable from index.js");
  const pending = new Set();
  let finishRun = () => {};
  const ctx = {
    MOCHI_PET_RECONCILE_MS: 5000,
    nextReconcileDelay: (delay) => delay,
    reconcileMochiOnce: () => new Promise((resolve) => { finishRun = resolve; }),
    setTimeout: (fn, ms) => {
      const handle = { fn, ms, unref() {} };
      pending.add(handle);
      return handle;
    },
    clearTimeout: (handle) => { pending.delete(handle); },
    console,
    resetReconcileCadence: null,
  };
  const { runReconcileTick, reset } = vm.runInNewContext(
    `${MAIN.slice(start, end)}\n({ runReconcileTick, reset: () => resetReconcileCadence() })`,
    ctx,
  );
  runReconcileTick();
  finishRun("active");
  await flush();
  assert.equal(pending.size, 1, "the first tick schedules the next");
  const [fired] = pending;
  pending.delete(fired);
  fired.fn();
  reset();
  finishRun("active");
  await flush();
  assert.equal(pending.size, 1, "one chain after a reset that landed mid-tick");
});

test("a refused read of the host's drops the pet's kept credential", () => {
  // After a gateway restart the host's read is refused before it gets a new
  // credential; the pet's own, kept from before, is dead too.
  const init = body("function initMochi(");
  assert.match(init, /onRefused: \(\) => \{ cachedGatewayAuth = \{ value: "" \}; \}/);
});

test("apply-now takes no read of the host's sent before it", () => {
  const start = MAIN.indexOf('ipcMain.handle("mochi-instances:apply-now"');
  assert.ok(start !== -1, "the apply-now handler must remain in index.js");
  const handler = MAIN.slice(start, MAIN.indexOf("\n  });", start));
  const forget = handler.indexOf("appListLook.forget()");
  assert.ok(forget !== -1, "the handler must forget the host's earlier reads");
  assert.ok(forget < handler.indexOf("reconcileMochiAfterCurrent()"), "before the run it starts");
});
