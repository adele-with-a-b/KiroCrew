"use strict";

/**
 * app-list-feed.js — the shell's one read of its own gateway's app list.
 *
 * Several main-process loops need `/api/apps` from this shell's gateway: the desktop
 * window host, and the loops older shell code runs for the apps that predate it. The
 * host reads the list on its tick and publishes each answer here. Every other loop is
 * a consumer: on its own tick it takes the last answer instead of asking the gateway,
 * and asks on its own only when no answer has landed since its previous look (the
 * host is not started yet, is stopped or suspended, or is still inside a slow tick).
 *
 * An answer is `{status, body, at}`: the HTTP status, null when the request got no
 * response; the parsed body of a 200, else null; and when it landed. Each consumer
 * reads it with the same rules it reads its own response with. A refused credential
 * (401 or 403) is never handed on: each loop re-resolves its own, as when it asked.
 *
 * Each new answer is also heard by every consumer at once. When what it says for a
 * consumer differs from what the last one said, the consumer reconciles now, so a
 * change reaches it on the host's read rather than on its own next tick.
 */

/** @param {{now?: () => number}} [opts] */
function createAppListFeed({ now = Date.now } = {}) {
  /** @type {{status: number|null, body: unknown, at: number}|null} */
  let last = null;
  const consumers = new Set();

  function handedOn(answer) {
    return answer.status !== 401 && answer.status !== 403;
  }

  /** Hand on one answer the reader got: *status* null when no response came. */
  function publish(status, body) {
    const code = typeof status === "number" ? status : null;
    last = { status: code, body: code === 200 ? body : null, at: now() };
    if (!handedOn(last)) return;
    for (const consumer of [...consumers]) consumer.hear(last);
  }

  /**
   * One loop that takes the list from here. *stateOf(answer)* is what that loop reads
   * off an answer, null when it says nothing (no response, an error status, a body the
   * loop cannot read); *onChange()* runs when an answer says something other than the
   * last one that said anything.
   */
  function consumer({ stateOf, onChange }) {
    let lookedAt = -Infinity;
    let heard;
    const self = {
      hear(answer) {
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
      /** The answer that landed since this loop's previous look, else null: then it asks. */
      look() {
        const since = lookedAt;
        lookedAt = now();
        return last && last.at >= since && handedOn(last) ? last : null;
      },
      close() {
        consumers.delete(self);
      },
    };
    consumers.add(self);
    return self;
  }

  return { publish, consumer };
}

module.exports = { createAppListFeed };
