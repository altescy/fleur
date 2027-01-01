import { Sub, subscriptionManager } from "./effects"
import { diff } from "./diff"
import { DomEventOrigin, domEventOrigin, withDomEventOrigin } from "./events"
import { patch } from "./patch"
import { Dispatch, Msg, RuntimeComponent, VNode } from "./types"
import { wrapDispatch } from "./vdom"

const program =
  <Model,>({ init, update, view, subscriptions = () => Sub.none() }: RuntimeComponent<Model>) =>
  (mountEl: HTMLElement): void => {
    let model: Model
    let vnode: VNode | undefined
    let root: Node = document.createComment("root")

    const queue: { message: Msg; origin?: DomEventOrigin }[] = []
    // Queue synchronous notifications until the initial subscriptions are registered.
    let running = true

    const dispatch: Dispatch = msg => {
      queue.push({ message: msg, origin: domEventOrigin() })
      process()
    }

    const process = (): void => {
      if (running) return
      running = true

      try {
        for (let next = queue.shift(); next; next = queue.shift()) {
          const { message, origin } = next
          withDomEventOrigin(origin, () => {
            const [m, cmd] = update(model, message)
            const changed = !Object.is(model, m)
            model = m
            render()
            // Subscriptions are a function of the immutable model. A notification
            // with no state change must not recreate its own source.
            if (changed) refreshSubs(subscriptions(model))
            runCmd(cmd)
          })
        }
      } finally {
        running = false
      }
    }

    const runCmd = (cmd: (dispatch: Dispatch) => void): void => cmd(dispatch)

    const refreshSubs = subscriptionManager(dispatch)

    const render = (): void => {
      const newVNode = wrapDispatch(dispatch, view(model))
      const patches = diff(vnode, newVNode)
      if (patches.length > 0) {
        root = patch(root, patches)
        vnode = newVNode
      }
    }

    const [m0, c0] = init()
    model = m0
    mountEl.appendChild(root)

    render()
    refreshSubs(subscriptions(model))
    running = false
    process()
    runCmd(c0)
  }

export { program }
