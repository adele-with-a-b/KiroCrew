"use strict";

/**
 * One read of the shell's own `/api/apps` (app-list-feed.js).
 *
 * The window host reads the list on its tick and publishes each answer; the
 * companion takes the last answer instead of asking the gateway itself, and hears
 * every answer at once so a change reaches it on the host's read. The pet, whose
 * index.js cannot load outside Electron, is pinned in mochi/test/sharedAppList.test.js.
 *
 * Driven with the real host over a canned fetch and the real companion over a
 * stubbed `http`, every tick called directly on a hand-moved feed clock.
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const Module = require("node:module");
const path = require("node:path");

const { createAppListFeed } = require("../app-list-feed");
const { createAppWindowHost } = require("../app-window-host");

const BACKEND = "http://127.0.0.1:5476";
const COMPANION = path.join(__dirname, "..", "crew-companion", "index.js");

const companionRow = (enabled, manifest = {}) => ({
  name: "crew-companion",
  enabled,
  origin: "builtin",
  manifest: { name: "crew-companion", ...manifest },
});
const HOSTED = { desktop: { windows: [{ id: "pet", entry: "desktop/pet.mjs", kind: "overlay" }] } };

const settle = async () => {
  for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

// ── The feed alone ───────────────────────────────────────────────────────────

test("a loop is handed the answer that landed since its previous look, else it asks", () => {
  let clock = 0;
  const feed = createAppListFeed({ now: () => clock });
  const loop = feed.consumer({ stateOf: () => null, onChange() {} });
  clock = 1;
  assert.equal(loop.look(), null, "nothing read yet: the loop asks");
  clock = 2;
  feed.publish(200, [{ name: "a" }]);
  clock = 3;
  assert.deepEqual(loop.look(), { status: 200, body: [{ name: "a" }], at: 2 });
  clock = 4;
  assert.equal(loop.look(), null, "no new answer since the previous look: the loop asks");
  clock = 5;
  feed.publish(null);
  clock = 6;
  assert.deepEqual(loop.look(), { status: null, body: null, at: 5 }, "no response is an answer too");
});

test("a refused credential is never handed on: each loop re-resolves its own", () => {
  let clock = 0;
  const feed = createAppListFeed({ now: () => clock });
  let heard = 0;
  const loop = feed.consumer({ stateOf: () => { heard += 1; return "x"; }, onChange() {} });
  for (const status of [401, 403]) {
    clock += 1;
    feed.publish(status);
    clock += 1;
    assert.equal(loop.look(), null, `${status}: the loop asks with its own credential`);
  }
  assert.equal(heard, 0, "a refusal is not heard either");
});

test("an answer that says something new for a loop reconciles it, the same thing or nothing does not", () => {
  let clock = 0;
  const feed = createAppListFeed({ now: () => ++clock });
  let changes = 0;
  feed.consumer({
    stateOf: (answer) => (answer.status === 200 ? String(answer.body.on) : null),
    onChange: () => { changes += 1; },
  });
  feed.publish(200, { on: true });
  assert.equal(changes, 1, "the first answer that says anything");
  feed.publish(200, { on: true });
  feed.publish(null);
  feed.publish(500);
  assert.equal(changes, 1, "the same thing, or nothing, changes nothing");
  feed.publish(200, { on: false });
  assert.equal(changes, 2);
  feed.publish(200, { on: false });
  assert.equal(changes, 2);
});

test("a loop that throws does not stop another, and a closed loop hears nothing", () => {
  const feed = createAppListFeed();
  const heard = [];
  feed.consumer({ stateOf: () => { throw new Error("bad"); }, onChange() {} });
  feed.consumer({ stateOf: () => "x", onChange: () => { throw new Error("bad"); } });
  const kept = feed.consumer({ stateOf: (a) => a.body, onChange: () => heard.push("kept") });
  const closed = feed.consumer({ stateOf: (a) => a.body, onChange: () => heard.push("closed") });
  closed.close();
  feed.publish(200, "on");
  assert.deepEqual(heard, ["kept"]);
  kept.close();
});

// ── The host and the companion, wired as main.js wires them ───────────────────

/** A gateway answering the host's fetch and the companion's own `http.get`. */
function gateway(rows) {
  const g = { rows, ownRows: null, status: 200, hostReads: 0, companionReads: 0 };
  g.fetchImpl = async () => {
    g.hostReads += 1;
    if (g.status instanceof Error) throw g.status;
    return { status: g.status, json: async () => g.rows };
  };
  g.http = {
    get(_url, _opts, cb) {
      g.companionReads += 1;
      const failed = g.status instanceof Error;
      const body = JSON.stringify(g.ownRows || g.rows);
      const req = {
        handlers: {},
        on(evt, fn) { this.handlers[evt] = fn; return this; },
        destroy() {},
      };
      setImmediate(() => {
        if (failed) {
          if (req.handlers.error) req.handlers.error(g.status);
          return;
        }
        cb({
          statusCode: g.status,
          on(evt, fn) {
            if (evt === "data") fn(body);
            if (evt === "end") fn();
          },
        });
      });
      return req;
    },
  };
  return g;
}

/** The companion's window modules, counting the overlay it opens and closes. */
function companionWindows() {
  const w = { opened: 0, closed: 0, open: false };
  const noop = () => {};
  w.module = {
    setOverlayTarget: noop,
    setPanelTarget: noop,
    setGalleryTarget: noop,
    setOverlayLogger: noop,
    setPanelLogger: noop,
    setGalleryLogger: noop,
    registerPanelIpc: noop,
    registerGalleryIpc: noop,
    registerOverlayIpc: noop,
    setAppearanceChangedHandler: noop,
    setPanelClosedHandler: noop,
    setGalleryOpenedHandler: noop,
    setGalleryClosedHandler: noop,
    broadcastToPets: noop,
    overlayMayBeNonActivatable: () => true,
    openPetWindow: () => { w.opened += 1; w.open = true; },
    closePetWindow: () => { if (w.open) w.closed += 1; w.open = false; },
    closePanelWindow: noop,
    closeGalleryWindow: noop,
    petWindowCount: () => (w.open ? 1 : 0),
    rearmBlankedCompanionWindows: () => 0,
    stopHitboxPoll: noop,
  };
  return w;
}

function loadCompanion(g, w) {
  const originalLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (request === "electron") {
      return { ipcMain: { on() {}, handle() {}, removeHandler() {} }, BrowserWindow: { fromWebContents: () => null } };
    }
    if (request === "http" || request === "node:http") return g.http;
    if (/^\.\/(pet|panel|gallery|page)/.test(request)) return w.module;
    return originalLoad(request, parent, isMain);
  };
  try {
    delete require.cache[require.resolve(COMPANION)];
    return require(COMPANION);
  } finally {
    Module._load = originalLoad;
  }
}

function hostElectron() {
  return {
    BrowserWindow: class {},
    screen: { on() {}, removeListener() {} },
    ipcMain: { on() {}, removeListener() {}, handle() {}, removeHandler() {} },
    globalShortcut: { isRegistered: () => false, register: () => true, unregister() {} },
  };
}

/**
 * The companion and the host started in main.js's order (the companion first) on
 * one feed. Each step moves the feed clock, as five seconds between ticks would.
 */
async function wired(t, rows) {
  let clock = 1_000_000;
  const feed = createAppListFeed({ now: () => clock });
  const g = gateway(rows);
  const w = companionWindows();
  const companion = loadCompanion(g, w);
  const host = createAppWindowHost({
    electron: hostElectron(),
    backendUrl: BACKEND,
    preloadPath: "/shell/app-window-preload.js",
    fetchGatewayAuth: async () => ({ value: "tok", viaCookie: false }),
    fetchImpl: g.fetchImpl,
    platform: "darwin",
    appListFeed: feed,
  });
  t.after(() => {
    companion.shutdownCrewCompanion();
    host.stop();
  });
  companion.initCrewCompanion({
    backendUrl: BACKEND,
    fetchGatewayAuth: async () => ({ value: "tok" }),
    glog: () => {},
    appListFeed: feed,
  });
  await settle();
  clock += 1;
  await host.start();
  await settle();
  const hostTick = async () => {
    clock += 5_000;
    await host.reconcileOnce();
    await settle();
  };
  const companionTick = async () => {
    clock += 1;
    await companion.reconcileOnce();
    await settle();
  };
  return { g, w, host, hostTick, companionTick };
}

test("with the host and the companion both running, a tick asks the gateway once, not twice", async (t) => {
  const { g, hostTick, companionTick } = await wired(t, [companionRow(true)]);
  assert.equal(g.companionReads, 1, "the companion's first tick, before the host starts, asks once");
  assert.equal(g.hostReads, 1);
  for (let i = 0; i < 6; i += 1) {
    await hostTick();
    await companionTick();
  }
  assert.equal(g.hostReads, 7, "the host still reads once a tick");
  assert.equal(g.companionReads, 1, "the companion asks nothing more of its own");
});

test("the companion acts on the list the host read, not on one of its own", async (t) => {
  const { g, w, hostTick, companionTick } = await wired(t, [companionRow(false)]);
  assert.equal(w.opened, 0);
  // Its own read would say off; the host's says on.
  g.ownRows = [companionRow(false)];
  g.rows = [companionRow(true)];
  await hostTick();
  await companionTick();
  assert.equal(w.opened, 1, "the host's answer opened the companion");
  assert.equal(g.companionReads, 1);
});

test("a change the host reads reaches the companion at once, before its own next tick", async (t) => {
  const { g, w, hostTick } = await wired(t, [companionRow(true)]);
  assert.equal(w.opened, 1);
  g.rows = [companionRow(false)];
  await hostTick();
  assert.equal(w.closed, 1, "turned off: closed on the host's read");
  g.rows = [companionRow(true)];
  await hostTick();
  assert.equal(w.opened, 2, "turned on: opened on the host's read");
  g.rows = [companionRow(true, HOSTED)];
  await hostTick();
  assert.equal(w.closed, 2, "served by the window host: the built-in windows stand down");
  assert.equal(g.companionReads, 1, "none of it asked the gateway again");
});

test("the gateway away, then back: one read a tick, and the companion recovers", async (t) => {
  const { g, w, hostTick, companionTick } = await wired(t, [companionRow(true)]);
  g.status = new Error("connect ECONNREFUSED");
  for (let i = 0; i < 2; i += 1) {
    await hostTick();
    await companionTick();
  }
  assert.equal(w.closed, 0, "a gateway that cannot answer changes nothing on screen");
  assert.equal(g.companionReads, 1, "and the companion does not ask it on its own");
  const before = g.hostReads;
  g.status = 200;
  g.rows = [companionRow(false)];
  await hostTick();
  assert.equal(g.hostReads - before, 1, "back: one read");
  assert.equal(w.closed, 1, "the companion follows what the gateway said on its return");
  await companionTick();
  assert.equal(g.companionReads, 1);
});

test("off and with no app declaring windows, the companion asks nothing while the host reads; with the host stopped it asks again", async (t) => {
  const { g, host, hostTick, companionTick } = await wired(t, [companionRow(false)]);
  for (let i = 0; i < 3; i += 1) {
    await hostTick();
    await companionTick();
  }
  assert.equal(g.companionReads, 1);
  host.stop();
  await companionTick();
  await companionTick();
  assert.equal(g.companionReads, 3, "no host read since its previous look: it reads on its own");
});
