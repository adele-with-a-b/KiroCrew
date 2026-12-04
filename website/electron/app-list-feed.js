"use strict";

/**
 * app-list-feed.js — the shell's one read of its own gateway's app list.
 *
 * Several main-process loops need `/api/apps` from this shell's gateway: the desktop
 * window host, and the loops older shell code runs for the apps that predate it. The
 * host reads the list on its tick and publishes each answer here. Every other loop is
 * a consumer: on its own tick it takes the last answer instead of asking the gateway,
 * and asks on its own only when there is none it may take: none landed since its
 * previous look, the last one is older than `MAX_ANSWER_AGE_MS`, or it was asked
 * before the loop's own `forget()`. The host clears the feed when it stops or
 * suspends, so a loop then asks on its own at once.
 *
 * An answer is `{status, body, at, askedAt}`: the HTTP status, null when the request
 * got no response; the parsed body of a 200, else null; when it landed; and when the
 * host sent the request. Each consumer reads it with the same rules it reads its own
 * response with.
 *
 * A refused read (401 or 403) is never handed on as an answer. The host publishes it
 * before it resolves a new credential, and every consumer's `onRefused()` drops the
 * credential that loop keeps, so its next request or window resolves a new one: the
 * refusal says that credentials of this gateway's minting may be dead (a restart).
 *
 * Each new answer is also heard by every consumer at once. When what it says for a
 * consumer differs from what the last one said, the consumer reconciles now, so a
 * change reaches it on the host's read rather than on its own next tick.
 */

/** Twice the window host's tick (app-window-host.js `TICK_MS`): older is not handed on. */
const MAX_ANSWER_AGE_MS = 10_000;

/** @param {{now?: () => number}} [opts] */
function createAppListFeed({ now = Date.now } = {}) {
  /** @type {{status: number|null, body: unknown, at: number, askedAt: number}|null} */
  let last = null;
  const consumers = new Set();

  function handedOn(answer) {
    return answer.status !== 401 && answer.status !== 403;
  }

  /**
   * Hand on one answer the reader got: *status* null when no response came, *askedAt*
   * when the request was sent (on this feed's clock), when it landed if not given.
   */
  function publish(status, body, askedAt) {
    const code = typeof status === "number" ? status : null;
    const at = now();
    last = { status: code, body: code === 200 ? body : null, at, askedAt: typeof askedAt === "number" ? askedAt : at };
    const answer = last;
    for (const consumer of [...consumers]) {
      if (handedOn(answer)) consumer.hear(answer);
      else consumer.refused();
    }
  }

  /** Drop the kept answer: the reader stopped, so none of it is current any more. */
  function clear() {
    last = null;
  }

  /**
   * One loop that takes the list from here. *stateOf(answer)* is what that loop reads
   * off an answer, null when it says nothing (no response, an error status, a body the
   * loop cannot read); *onChange()* runs when an answer says something other than the
   * last one that said anything; *onRefused()* drops the credential the loop keeps.
   */
  function consumer({ stateOf, onChange, onRefused }) {
    let lookedAt = -Infinity;
    let forgotAt = -Infinity;
    let heard;
    const self = {
      hear(answer) {
        if (answer.askedAt <= forgotAt) return;
        let state = null;
        try {
          state = stateOf(answer);
        } catch {
          state = null;
        }
        if (state === null || state === heard) return;
        heard = state;
        try {
          onChange();
        } catch {
          /* one consumer never stops the others */
        }
      },
      refused() {
        try {
          if (onRefused) onRefused();
        } catch {
          /* one consumer never stops the others */
        }
      },
      /**
       * The answer that landed since this loop's previous look, no older than
       * `MAX_ANSWER_AGE_MS` and asked after its last `forget()`; else null: then it asks.
       */
      look() {
        const since = lookedAt;
        lookedAt = now();
        if (!last || !handedOn(last) || last.at < since || last.askedAt <= forgotAt) return null;
        return lookedAt - last.at <= MAX_ANSWER_AGE_MS ? last : null;
      },
      /**
       * Take no answer asked before now, nor in this same millisecond: the loop itself
       * just changed what the list says (a turn-off), so an earlier read, landed or
       * still on its way, is stale.
       */
      forget() {
        forgotAt = now();
      },
      close() {
        consumers.delete(self);
      },
    };
    consumers.add(self);
    return self;
  }

  return { publish, clear, consumer };
}

module.exports = { MAX_ANSWER_AGE_MS, createAppListFeed };
