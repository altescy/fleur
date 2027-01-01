import { Dispatch, Msg, Subscription, SubscriptionHandle, VNode } from "./types"
import { wrapDispatch } from "./vdom"

const Cmd = {
  none: (): ((dispatch: Dispatch) => void) => () => {},
  batch:
    (cmds: Array<(dispatch: Dispatch) => void>) =>
    (dispatch: Dispatch): void => {
      for (const c of cmds) c(dispatch)
    },
  map:
    (tagger: (msg: Msg) => Msg, cmd: (dispatch: Dispatch) => void) =>
    (dispatch: Dispatch): void =>
      cmd((m) => dispatch(tagger(m))),
  task:
    <T, E = Error>(fn: () => Promise<T>, ok: (value: T) => Msg, err: (error: E) => Msg) =>
    (dispatch: Dispatch): Promise<void> =>
      fn().then(
        (value) => dispatch(ok(value)),
        (error: E) => dispatch(err(error)),
      ),
}

class Interval implements Subscription {
  constructor(readonly key: string, readonly ms: number, readonly tagger: (time: number) => Msg) {}

  start(dispatch: Dispatch): SubscriptionHandle {
    let tagger = this.tagger
    const id = setInterval(() => dispatch(tagger(Date.now())), this.ms)
    return Object.assign(() => clearInterval(id), {
      update: (next: Subscription) => {
        if (!(next instanceof Interval) || next.ms !== this.ms) return false
        tagger = next.tagger
        return true
      },
    })
  }
}

type Tagger = (msg: Msg) => Msg

class MappedSubscription implements Subscription {
  constructor(readonly source: Subscription, readonly tagger: Tagger) {}

  get key(): string {
    return this.source.key
  }

  start(dispatch: Dispatch): SubscriptionHandle {
    const { stop, update } = activate(this, dispatch)
    return Object.assign(stop, { update })
  }
}

const identity: Tagger = msg => msg
// Compare descriptions independently of when (or whether) the source emits.
// A shared prototype method can read different options on its receiver.
const configurationKeys = (source: Subscription) =>
  Object.keys(source).filter(key => key !== "key" && key !== "identity" && key !== "start")
const sameOption = (before: PropertyDescriptor, after: PropertyDescriptor | undefined) => {
  if (!after?.enumerable) return false
  if ("value" in before) return "value" in after && Object.is(before.value, after.value)
  return !("value" in after) && before.get === after.get && before.set === after.set
}
const matchSource = (source: Subscription): ((next: Subscription) => boolean) => {
  const { identity, start } = source
  if (identity !== undefined) return next => next.identity === identity
  // Capture descriptors before startup without invoking user-defined getters.
  const options = configurationKeys(source).map(key => [key, Object.getOwnPropertyDescriptor(source, key)!] as const)
  return next => next.identity === undefined && next.start === start &&
    options.length === configurationKeys(next).length &&
    options.every(([key, option]) => sameOption(option, Object.getOwnPropertyDescriptor(next, key)))
}
const describeSource = (sub: Subscription) =>
  sub instanceof MappedSubscription ? sub : { source: sub, tagger: identity }

// Each program owns its source handle. Mapping changes only how messages are delivered.
const activate = (sub: Subscription, dispatch: Dispatch) => {
  let current = describeSource(sub)
  const matches = matchSource(current.source)
  let stopped = false
  let pending: Msg[] | undefined
  const handle = current.source.start(msg => {
    if (stopped) return
    if (pending) pending.push(msg)
    else dispatch(current.tagger(msg))
  })
  return {
    stop() {
      if (stopped) return
      stopped = true
      handle()
    },
    update(next: Subscription) {
      if (stopped) return false
      const candidate = describeSource(next)
      // A source may emit synchronously before deciding whether to accept.
      // Deliver those messages only after committing the new mapping.
      const messages: Msg[] = []
      pending = messages
      try {
        const accepted = handle.update?.(candidate.source) ?? matches(candidate.source)
        if (!accepted) return false
        current = candidate
      } finally {
        pending = undefined
      }
      for (const msg of messages) dispatch(current.tagger(msg))
      return true
    },
  }
}

const Sub = {
  none: (): Subscription[] => [],
  batch: (subs: Subscription[][]): Subscription[] => subs.flat(),
  map: (tagger: Tagger, subs: Subscription[]): Subscription[] =>
    subs.map(sub => {
      const { source, tagger: inner } = describeSource(sub)
      return new MappedSubscription(source, msg => tagger(inner(msg)))
    }),
  interval: (key: string, ms: number, tagger: (time: number) => Msg): Subscription[] =>
    [new Interval(key, ms, tagger)],
}

export const subscriptionManager = (dispatch: Dispatch) => {
  const active = new Map<string, ReturnType<typeof activate>>()
  const reconcile = (subscriptions: Subscription[]): void => {
    const next = new Map(subscriptions.map((s) => [s.key, s]))
    for (const [key, handle] of active) {
      const sub = next.get(key)
      if (sub && handle.update(sub)) {
        next.delete(key)
      } else {
        handle.stop()
        active.delete(key)
      }
    }
    for (const [key, sub] of next) active.set(key, activate(sub, dispatch))
  }

  // A nested refresh requests a new snapshot. Finish registering or disposing
  // the current handles before reconciling the latest requested snapshot.
  let refreshing = false
  let pending: Subscription[] | undefined
  return (subscriptions: Subscription[]): void => {
    pending = subscriptions
    if (refreshing) return
    refreshing = true
    try {
      while (pending) {
        const next = pending
        pending = undefined
        reconcile(next)
      }
    } finally {
      refreshing = false
    }
  }
}

const Html = {
  map: (fn: (msg: Msg) => Msg, vnode: VNode): VNode => wrapDispatch((m) => fn(m), vnode),
}

export { Cmd, Html, Sub }
