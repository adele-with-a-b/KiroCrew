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

const { MAX_ANSWER_AGE_MS, createAppListFeed } = require("../app-list-feed");
const { TICK_MS, createAppWindowHost } = require("../app-window-host");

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
  assert.deepEqual(loop.look(), { status: 200, body: [{ name: "a" }], at: 2, askedAt: 2 });
  clock = 4;
  assert.equal(loop.look(), null, "no new answer since the previous look: the loop asks");
  clock = 5;
  feed.publish(null);
  clock = 6;
  assert.deepEqual(loop.look(), { status: null, body: null, at: 5, askedAt: 5 }, "no response is an answer too");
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

test("an answer older than twice the host's tick is not handed on: the loop asks itself", () => {
  assert.equal(MAX_ANSWER_AGE_MS, 2 * TICK_MS);
  let clock = 0;
  const feed = createAppListFeed({ now: () => clock });
  const atBound = feed.consumer({ stateOf: () => null, onChange() {} });
  const pastBound = feed.consumer({ stateOf: () => null, onChange() {} });
  feed.publish(200, []);
  clock = MAX_ANSWER_AGE_MS;
  assert.notEqual(atBound.look(), null, "at the bound: handed on");
  clock = MAX_ANSWER_AGE_MS + 1;
  assert.equal(pastBound.look(), null, "past it: the loop asks");
});

test("a loop that forgets takes no read sent before, whether landed or still on its way", () => {
  let clock = 0;
  const feed = createAppListFeed({ now: () => clock });
  let changes = 0;
  const loop = feed.consumer({ stateOf: (a) => a.body.on, onChange: () => { changes += 1; } });
  clock = 10;
  feed.publish(200, { on: "yes" }, 9);
  assert.equal(changes, 1);
  clock = 20;
  loop.forget();
  // Sent at 19, before the forget, and landing after it.
  clock = 21;
  feed.publish(200, { on: "stale" }, 19);
  assert.equal(changes, 1, "a read sent before the forget says nothing");
  clock = 22;
  assert.equal(loop.look(), null, "and is not taken: the loop asks");
  clock = 23;
  feed.publish(200, { on: "no" }, 23);
  assert.equal(changes, 2);
  clock = 24;
  assert.deepEqual(loop.look().body, { on: "no" }, "a read sent after it is taken");
});

test("a refused read reaches every loop's onRefused, and is no answer", () => {
  const feed = createAppListFeed();
  const calls = [];
  const loop = feed.consumer({
    stateOf: () => "x",
    onChange: () => calls.push("change"),
    onRefused: () => calls.push("refused"),
  });
  feed.publish(401);
  feed.publish(403);
  assert.equal(loop.look(), null);
  feed.publish(200, {});
  assert.deepEqual(calls, ["refused", "refused", "change"]);
});

test("the feed holds no answer once the host stops or suspends", async (t) => {
  for (const end of ["stop", "suspend"]) {
    const feed = createAppListFeed();
    const g = gateway([companionRow(true)]);
    const host = createAppWindowHost({
      electron: hostElectron(),
      backendUrl: BACKEND,
      preloadPath: "/shell/app-window-preload.js",
      fetchGatewayAuth: async () => ({ value: "tok", viaCookie: false }),
      fetchImpl: g.fetchImpl,
      platform: "darwin",
      appListFeed: feed,
    });
    t.after(() => host.stop());
    await host.start();
    assert.notEqual(feed.consumer({ stateOf: () => null, onChange() {} }).look(), null, `${end}: read`);
    host[end]();
    assert.equal(feed.consumer({ stateOf: () => null, onChange() {} }).look(), null, `${end}: nothing kept`);
  }
});

// ── The host and the companion, wired as main.js wires them ───────────────────

/** A gateway answering the host's fetch and the companion's own `http.get`. */
function gateway(rows) {
  // `hostStatuses`: statuses the host's next reads get, in order, before `status`.
  const g = { rows, ownRows: null, status: 200, hostStatuses: [], hostReads: 0, companionReads: 0 };
  g.fetchImpl = async () => {
    g.hostReads += 1;
    if (g.status instanceof Error) throw g.status;
    const status = g.hostStatuses.length ? g.hostStatuses.shift() : g.status;
    return { status, json: async () => g.rows };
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
  const w = { opened: 0, closed: 0, open: false, token: null };
  const noop = () => {};
  w.module = {
    // The credential the companion's windows would load with next.
    setOverlayTarget: (_url, token) => { w.token = token; },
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

/** The companion module; its `ipcMain.on` handlers land in *w.ipc* by channel. */
function loadCompanion(g, w) {
  w.ipc = {};
  const ipcMain = { on(channel, fn) { w.ipc[channel] = fn; }, handle() {}, removeHandler() {} };
  const originalLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (request === "electron") return { ipcMain, BrowserWindow: { fromWebContents: () => null } };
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
  const now = () => clock;
  const feed = createAppListFeed({ now });
  const g = gateway(rows);
  const w = companionWindows();
  const companion = loadCompanion(g, w);
  // Each resolve of the companion's credential chain gives a new one.
  const mints = { n: 0 };
  const host = createAppWindowHost({
    electron: hostElectron(),
    backendUrl: BACKEND,
    preloadPath: "/shell/app-window-preload.js",
    fetchGatewayAuth: async () => ({ value: "tok", viaCookie: false }),
    fetchImpl: g.fetchImpl,
    platform: "darwin",
    now,
    appListFeed: feed,
  });
  t.after(() => {
    companion.shutdownCrewCompanion();
    host.stop();
  });
  companion.initCrewCompanion({
    backendUrl: BACKEND,
    fetchGatewayAuth: async () => {
      mints.n += 1;
      return { value: `tok-${mints.n}` };
    },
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
  return { g, w, host, feed, mints, hostTick, companionTick, advance: (ms) => { clock += ms; } };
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

test("turning the companion off is not undone by a host read sent before it", async (t) => {
  const { g, w, hostTick, companionTick, advance } = await wired(t, [companionRow(true)]);
  assert.equal(w.opened, 1);
  await hostTick(); // the host's last read before the person acts: on
  // The person turns it off: the gateway says off now, and the host has not read since.
  g.ownRows = [companionRow(false)];
  advance(1);
  w.ipc["crew-companion:turn-off"]();
  assert.equal(w.closed, 1);
  const reads = g.companionReads;

  await companionTick();

  assert.equal(w.opened, 1, "the host's earlier read did not reopen it");
  assert.equal(g.companionReads, reads + 1, "it asked the gateway itself");
});

test("a refused host read makes the companion resolve a new credential for its next windows", async (t) => {
  const { g, w, mints, hostTick, companionTick } = await wired(t, [companionRow(true)]);
  assert.equal(w.token, "tok-1");
  // The gateway restarted: the host's next read is refused once, then answered.
  g.hostStatuses = [401];

  await hostTick();
  await companionTick();

  assert.equal(mints.n, 2, "the companion resolved its credential again");
  assert.equal(w.token, "tok-2", "and its windows load with the new one");
});
