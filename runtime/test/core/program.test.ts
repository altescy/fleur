import { expect, test } from "bun:test"

import { Cmd } from "../../src/core/effects"
import { program } from "../../src/core/program"
import type { Dispatch, Subscription } from "../../src/core/types"
import { text } from "../../src/core/vdom"

test("commands triggered by startup do not restart rebuilt subscriptions", async () => {
  const previous = globalThis.document
  const node = () => ({ childNodes: [] })
  globalThis.document = { createComment: node, createTextNode: node } as unknown as Document
  const mount = {
    appendChild(child: { parentNode?: unknown }) { child.parentNode = this },
    replaceChild(child: { parentNode?: unknown }) { child.parentNode = this },
  } as unknown as HTMLElement
  try {
    for (const [asyncStart, asyncTask, changeModel] of [
      [false, false, false], [false, true, false], [true, false, false], [true, true, false],
      [true, true, true], [false, false, true],
    ]) {
      const events: string[] = []
      class Feed implements Subscription {
        key = "feed"
        start(dispatch: Dispatch) {
          events.push("start")
          const notify = () => dispatch({ type: "ready" })
          if (events.length < 10) {
            if (asyncStart) queueMicrotask(notify)
            else notify()
          }
          return () => { events.push("stop") }
        }
      }
      program<number>({
        init: () => [0, Cmd.none()],
        subscriptions: () => changeModel ? [new Feed()] : [{ key: "feed", start: d => new Feed().start(d) }],
        update: (n, msg) => {
          events.push(msg.type)
          if (msg.type !== "ready") return [n, Cmd.none()]
          const done = () => ({ type: "done" })
          return [changeModel ? n + 1 : n, asyncTask ? Cmd.task(() => Promise.resolve(), done, done) : dispatch => dispatch(done())]
        },
        view: () => text("test"),
      })(mount)
      await new Promise(resolve => setTimeout(resolve, 0))
      expect(events).toEqual(["start", "ready", "done"])
    }
  } finally {
    globalThis.document = previous
  }
})

test("the initial subscription can dispatch immediately without duplicate starts or leaks", () => {
  const previous = globalThis.document
  const node = () => ({ childNodes: [] })
  globalThis.document = { createComment: node, createTextNode: node } as unknown as Document
  const mount = {
    appendChild(child: { parentNode?: unknown }) { child.parentNode = this },
    replaceChild(child: { parentNode?: unknown }) { child.parentNode = this },
  } as unknown as HTMLElement
  try {
    for (const { limit, useClass, identity } of [
      { limit: 1 }, { limit: 2 }, { limit: 2, useClass: true }, { limit: 2, useClass: true, identity: "stream:active" },
    ]) {
      const log: string[] = []
      const source: Subscription = {
        key: "stream",
        start(dispatch) {
          if (log.includes("start")) throw new Error("restarted during initial notification")
          log.push("start")
          dispatch({ type: "initial" })
          log.push("registered")
          return () => { log.push("stop") }
        },
      }
      class Stream implements Subscription {
        key = source.key
        identity = identity
        start(dispatch: Dispatch) { return source.start(dispatch) }
      }
      program<number>({
        init: () => [0, dispatch => dispatch({ type: "command" })],
        subscriptions: n => {
          if (n >= limit) return []
          return [useClass ? new Stream() : { ...source }]
        },
        update: (n, msg) => {
          log.push(msg.type)
          return [n + 1, Cmd.none()]
        },
        view: () => text("test"),
      })(mount)
      expect(log).toEqual(limit === 1
        ? ["start", "registered", "initial", "stop", "command"]
        : ["start", "registered", "initial", "command", "stop"])
    }
  } finally {
    globalThis.document = previous
  }
})
