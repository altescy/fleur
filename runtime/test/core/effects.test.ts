import { describe, expect, test } from "bun:test"

import { Cmd, Sub, subscriptionManager } from "../../src/core/effects"
import type { Dispatch, Subscription } from "../../src/core/types"
import { Http } from "../../src/http/client"

describe("Cmd.task", () => {
  test("dispatches ok message on resolve", async () => {
    const received: Array<{ type: string; value?: unknown }> = []
    const cmd = Cmd.task(
      () => Promise.resolve(42),
      (value) => ({ type: "OK", value }),
      (error) => ({ type: "ERR", value: error }),
    )

    cmd((msg) => received.push(msg))
    await Promise.resolve()

    expect(received).toEqual([{ type: "OK", value: 42 }])
  })

  test("dispatches err message on reject", async () => {
    const received: Array<{ type: string; value?: unknown }> = []
    const cmd = Cmd.task(
      () => Promise.reject(new Error("boom")),
      (value) => ({ type: "OK", value }),
      (error) => ({ type: "ERR", value: error instanceof Error ? error.message : error }),
    )

    cmd((msg) => received.push(msg))
    await Promise.resolve()
    await Promise.resolve()

    expect(received).toEqual([{ type: "ERR", value: "boom" }])
  })

  test("keeps update exceptions separate from task failures", async () => {
    const updateError = new Error("update failed")
    const received: string[] = []
    const cmd = Cmd.task(
      () => Promise.resolve(42),
      () => ({ type: "OK" }),
      () => ({ type: "ERR" }),
    )

    const result = cmd(msg => {
      received.push(msg.type)
      if (msg.type === "OK") throw updateError
    })
    await expect(result).rejects.toBe(updateError)
    expect(received).toEqual(["OK"])
  })
})

describe("Http.request", () => {
  test("returns response object with parsed json body", async () => {
    const originalFetch = globalThis.fetch
    globalThis.fetch = (() =>
      Promise.resolve({
        ok: true,
        status: 200,
        statusText: "OK",
        url: "https://example.com/todo",
        headers: new Headers({ "content-type": "application/json" }),
        json: () => Promise.resolve({ ok: true }),
      } as Response)) as typeof fetch

    try {
      await expect(Http.request({ method: "GET", url: "https://example.com/todo", expect: "json" })).resolves.toEqual({
        ok: true,
        status: 200,
        status_text: "OK",
        url: "https://example.com/todo",
        headers: { "content-type": "application/json" },
        body: { ok: true },
      })
    } finally {
      globalThis.fetch = originalFetch
    }
  })

  test("returns non-2xx response without rejecting", async () => {
    const originalFetch = globalThis.fetch
    globalThis.fetch = (() =>
      Promise.resolve({
        ok: false,
        status: 404,
        statusText: "Not Found",
        url: "https://example.com/todo",
        headers: new Headers({ "content-type": "application/json" }),
        json: () => Promise.resolve({ code: "not_found" }),
      } as Response)) as typeof fetch

    try {
      await expect(Http.request({ method: "GET", url: "https://example.com/todo", expect: "json" })).resolves.toMatchObject({
        ok: false,
        status: 404,
        status_text: "Not Found",
        body: { code: "not_found" },
      })
    } finally {
      globalThis.fetch = originalFetch
    }
  })

  test("includes the HTTP status in a body decoding failure", async () => {
    const originalFetch = globalThis.fetch
    globalThis.fetch = (() =>
      Promise.resolve(new Response("not JSON", { status: 502, statusText: "Bad Gateway" }))) as typeof fetch

    try {
      await expect(Http.request({ method: "GET", url: "https://example.com/todo", expect: "json" })).rejects.toMatchObject({
        kind: "decode",
        status: 502,
        status_text: "Bad Gateway",
      })
    } finally {
      globalThis.fetch = originalFetch
    }
  })

  test("rejects with timeout error when timed out", async () => {
    const originalFetch = globalThis.fetch
    globalThis.fetch = ((_: string | URL | Request, init?: RequestInit) =>
      new Promise((_, reject) => {
        const signal = init?.signal
        if (!signal) {
          reject(new Error("missing signal"))
          return
        }
        signal.addEventListener("abort", () => {
          reject(Object.assign(new Error("aborted"), { name: "AbortError" }))
        })
      })) as typeof fetch

    try {
      await expect(Http.request({ method: "GET", url: "https://example.com/todo", expect: "json", timeoutMs: 1 })).rejects.toMatchObject({
        kind: "timeout",
        status: null,
        status_text: null,
      })
    } finally {
      globalThis.fetch = originalFetch
    }
  })

  test("stringifies object body and sets content-type", async () => {
    const originalFetch = globalThis.fetch
    let capturedInit: RequestInit | undefined
    globalThis.fetch = ((_: string | URL | Request, init?: RequestInit) => {
      capturedInit = init
      return Promise.resolve({
        ok: true,
        status: 200,
        statusText: "OK",
        url: "https://example.com/todo",
        headers: new Headers({ "content-type": "text/plain" }),
        text: () => Promise.resolve("ok"),
      } as Response)
    }) as typeof fetch

    try {
      await expect(
        Http.request({ method: "POST", url: "https://example.com/todo", expect: "text", body: { done: false } }),
      ).resolves.toMatchObject({ body: "ok" })
      expect(capturedInit?.body).toBe('{"done":false}')
      expect(capturedInit?.headers).toMatchObject({ "Content-Type": "application/json" })
    } finally {
      globalThis.fetch = originalFetch
    }
  })
})

test("refreshes mapped taggers without restarting a timer, restarts on delay change and stops on removal", () => {
  const originalSet = globalThis.setInterval
  const originalClear = globalThis.clearInterval
  const timers: Array<{ tick: () => void; ms: number }> = []
  const cleared: number[] = []
  const received: string[] = []
  const refresh = subscriptionManager((msg) => received.push(msg.type))
  const clock = (name: string, ms: number) =>
    Sub.map((msg) => ({ type: name + msg.type }), Sub.interval("clock", ms, () => ({ type: name })))
  try {
    globalThis.setInterval = ((tick: () => void, ms: number) => timers.push({ tick, ms })) as typeof setInterval
    globalThis.clearInterval = ((id: number) => { cleared.push(id) }) as typeof clearInterval
    refresh(clock("a", 10))
    timers[0].tick()
    refresh(clock("b", 10))
    timers[0].tick()
    expect(timers).toHaveLength(1)
    expect(cleared).toEqual([])
    refresh(Sub.interval("clock", 10, () => ({ type: "plain" })))
    timers[0].tick()
    refresh(Sub.map(msg => ({ type: "outer:" + msg.type }), clock("c", 10)))
    timers[0].tick()
    expect(timers).toHaveLength(1)
    expect(cleared).toEqual([])
    refresh(clock("c", 20))
    expect(cleared).toEqual([1])
    expect(timers[1].ms).toBe(20)
    timers[1].tick()
    refresh(Sub.none())
    expect(cleared).toEqual([1, 2])
    expect(received).toEqual(["aa", "bb", "plain", "outer:cc", "cc"])
  } finally {
    globalThis.setInterval = originalSet
    globalThis.clearInterval = originalClear
  }
})

test("nested maps refresh independently in each program without reopening a custom source", () => {
  const listeners: Dispatch[] = []
  let stopped = 0
  const source: Subscription = {
    key: "stream",
    start(dispatch) {
      listeners.push(dispatch)
      return () => { stopped++ }
    },
  }
  const mapped = (name: string) => Sub.map(
    msg => ({ type: name + msg.type }),
    Sub.map(msg => ({ type: msg.type + name }), [source]),
  )
  const received: string[] = []
  const first = subscriptionManager(msg => received.push(msg.type))
  const second = subscriptionManager(msg => received.push(msg.type))
  const shared = mapped("a")
  first(shared)
  second(shared)
  first(mapped("b"))
  listeners[0]({ type: "1" })
  listeners[1]({ type: "2" })
  expect(received).toEqual(["b1b", "a2a"])
  expect(listeners).toHaveLength(2)
  expect(stopped).toBe(0)
  first([])
  first([])
  second([])
  expect(stopped).toBe(2)
})

test("a subscription can decline a refresh under the same key", () => {
  const events: string[] = []
  const source = (name: string): Subscription => ({
    key: "source",
    start() {
      events.push("start " + name)
      return Object.assign(() => { events.push("stop " + name) }, {
        update: () => { events.push("update " + name); return false },
      })
    },
  })
  const refresh = subscriptionManager(() => {})
  refresh(Sub.map(msg => msg, [source("a")]))
  refresh(Sub.map(msg => msg, [source("b")]))
  refresh([])
  expect(events).toEqual(["start a", "update a", "stop a", "start b", "stop b"])
})

describe("batch", () => {
  test("Cmd.batch runs every command in order", () => {
    const received: string[] = []
    const say = (type: string) => Cmd.map(() => ({ type }), (dispatch) => dispatch({ type: "inner" }))
    Cmd.batch([say("A"), Cmd.none(), say("B")])((msg) => received.push(msg.type))

    expect(received).toEqual(["A", "B"])
  })

  test("Sub.batch keeps every subscription with its key", () => {
    const subs = Sub.batch([Sub.interval("a", 10, () => ({ type: "A" })), Sub.none(), Sub.interval("b", 20, () => ({ type: "B" }))])

    expect(subs.map((sub) => sub.key)).toEqual(["a", "b"])
  })
})

test("notifications during source updates use the new mapping only on acceptance", () => {
  const received: string[] = []
  const refresh = subscriptionManager(msg => received.push(msg.type))
  let accept = true
  let stopped = 0
  const source: Subscription = {
    key: "stream",
    start: dispatch => Object.assign(() => { stopped++ }, {
      update() {
        dispatch({ type: "sync" })
        return accept
      },
    }),
  }
  const mapped = (name: string) => Sub.map(msg => ({ type: name + msg.type }), [source])
  refresh(mapped("old:"))
  refresh(mapped("new:"))
  expect(received).toEqual(["new:sync"])
  accept = false
  refresh(mapped("rejected:"))
  expect(received).toEqual(["new:sync"])
  expect(stopped).toBe(1)
  refresh([])
  expect(stopped).toBe(2)
})

test("refresh during start finishes registration before removing the handle", () => {
  const log: string[] = []
  const refresh = subscriptionManager(() => refresh([]))
  refresh([{
    key: "initial",
    start(dispatch) {
      log.push("start")
      dispatch({ type: "ready" })
      log.push("registered")
      return () => { log.push("stop") }
    },
  }])
  expect(log).toEqual(["start", "registered", "stop"])
  refresh([])
  expect(log).toHaveLength(3)
})

test("a synchronous startup cannot trigger its own implicit restart", () => {
  let starts = 0
  let stops = 0
  const start = (dispatch: Dispatch) => {
    if (++starts > 3) throw new Error("startup loop")
    dispatch({ type: "ready" })
    return () => { stops++ }
  }
  const feed = (identity?: string): Subscription => ({ key: "feed", identity, start })
  let identity: string | undefined
  const refresh = subscriptionManager(() => refresh([feed(identity)]))
  refresh([feed()])
  expect(starts).toBe(1)
  refresh([feed()])
  expect(starts).toBe(1)
  identity = "changed"
  refresh([feed(identity)])
  expect(starts).toBe(2)
  refresh([])
  expect(stops).toBe(2)
})

test("startup refreshes keep synchronous peers but honor explicit configuration changes", () => {
  const events: string[] = []
  const source = (key: string, identity?: string): Subscription => ({
    key, identity,
    start(dispatch) {
      if (events.length > 10) throw new Error("startup loop")
      const name = identity ?? key
      events.push("start " + name)
      dispatch({ type: "ready" })
      return () => { events.push("stop " + name) }
    },
  })
  const sources = (channel: string) => [source("a", "a"), source("b", "b"), source("feed", channel)]
  const refresh = subscriptionManager(() => refresh(sources("two")))
  refresh(sources("one"))
  expect(events).toEqual(["start a", "start b", "start one", "stop one", "start two"])
  refresh([])
  expect(events.slice(-3)).toEqual(["stop a", "stop b", "stop two"])
})

test("switching synchronous sources retires the old listener before installing the new mapping", () => {
  const events: string[] = []
  const listeners: Dispatch[] = []
  const feed = (channel: string): Subscription => ({
    key: "feed",
    start(dispatch) {
      listeners.push(dispatch)
      dispatch({ type: channel + " ready" })
      return () => { events.push("stop " + channel) }
    },
  })
  const refresh = subscriptionManager(msg => events.push(msg.type))
  refresh([feed("a")])
  refresh(Sub.map(msg => ({ type: "new " + msg.type }), [feed("b")]))
  listeners[0]({ type: "stale" })
  listeners[1]?.({ type: "data" })
  refresh([])
  expect(events).toEqual(["a ready", "stop a", "new b ready", "new data", "stop b"])
})

test("plain sources reuse a stable start function or explicit identity and restart on change", () => {
  const events: string[] = []
  const refresh = subscriptionManager(msg => events.push(msg.type))
  const start = (name: string) => (dispatch: Dispatch) => {
    dispatch({ type: "start " + name })
    return () => { events.push("stop " + name) }
  }
  const a = start("a")
  refresh([{ key: "feed", start: a }])
  refresh([{ key: "feed", start: a }])
  refresh([{ key: "feed", start: start("b") }])
  refresh([{ key: "feed", identity: "room:1", start: start("c") }])
  refresh([{ key: "feed", identity: "room:1", start: start("ignored") }])
  refresh([{ key: "feed", identity: "room:2", start: start("d") }])
  refresh([])
  expect(events).toEqual(["start a", "stop a", "start b", "stop b", "start c", "stop c", "start d", "stop d"])
})

test("source comparison never reads option getters, including before handle.update", () => {
  const events: string[] = []
  const refresh = subscriptionManager(() => {})
  const start = () => {
    events.push("start")
    return () => { events.push("stop") }
  }
  const lazy = () => { throw new Error("unexpected option read") }
  const source = (get: () => number, begin = start): Subscription =>
    Object.defineProperty({ key: "feed", start: begin }, "option", { get, enumerable: true })

  refresh([source(lazy)])
  refresh([source(lazy)])
  refresh([source(() => 1)])
  refresh([])
  expect(events).toEqual(["start", "stop", "start", "stop"])

  events.length = 0
  const updatable = () => Object.assign(start(), {
    update: () => {
      events.push("update")
      return true
    },
  })
  refresh([source(lazy, updatable)])
  refresh([source(() => 2, updatable)])
  refresh([])
  expect(events).toEqual(["start", "update", "stop"])
})

test("shared methods reuse matching options and restart for a different channel", () => {
  const events: string[] = []
  const listeners: Array<() => void> = []
  class Feed implements Subscription {
    readonly key = "feed"
    constructor(readonly channel: string, readonly identity?: string) {}

    start(dispatch: Dispatch) {
      events.push("start " + this.channel)
      listeners.push(() => dispatch({ type: this.channel }))
      return () => { events.push("stop " + this.channel) }
    }
  }
  const refresh = subscriptionManager(msg => events.push(msg.type))
  const a = new Feed("A")
  refresh([a])
  refresh([a])
  refresh([new Feed("A")])
  refresh([new Feed("B")])
  listeners.forEach(notify => notify())
  refresh([])
  expect(events).toEqual(["start A", "stop A", "start B", "B", "stop B"])

  events.length = 0
  const feed = (channel: string) => new Feed(channel, "feed:" + channel)
  refresh([feed("A")])
  refresh(Sub.map(msg => ({ type: "mapped " + msg.type }), [feed("A")]))
  listeners.forEach(notify => notify())
  refresh([feed("B")])
  listeners.forEach(notify => notify())
  refresh([])
  expect(events).toEqual(["start A", "mapped A", "stop A", "start B", "B", "stop B"])
})
