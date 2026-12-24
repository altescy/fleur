from collections.abc import Callable, Sequence

from fleur import Array, Component, Cond, Expr, Model, Msg, MsgGroup, State, Sub, Update, View, bloom
from fleur.core import PointerEvent, array
from fleur.ui import Button, Text, VStack


class Pair(Model):
    x: State[int]
    y: State[int]


class Screen(Model):
    pair: State[Pair]
    n: State[int]
    delay: State[int]
    selected: State[int]
    tick: State[int]


class Child(MsgGroup):
    SELECT: Msg[PointerEvent] = Msg()


class Actions(MsgGroup):
    SWAP: Msg[PointerEvent] = Msg()
    SELECT: Msg[Child, int] = Msg()
    TICK: Msg[int, int] = Msg()


def test_model_bindings_after_update(chromium_title: Callable[[str], str]) -> None:
    child = Component(
        Pair(x=1, y=2),
        lambda _: Child.cases(Child.SELECT.then(State.unchanged())),
        lambda pair: Button("x=" + pair.x + ",y=" + pair.y, onclick=Child.SELECT, props={"id": "pair"}),
    )
    app = Component(
        Screen(pair=child.init.model, n=10, delay=1000, selected=0, tick=0),
        lambda model: Actions.cases(
            Actions.SWAP.then(
                State.set(Screen.pair[Pair.x], model.pair.y)
                & State.set(Screen.pair[Pair.y], model.pair.x)
                & State.set(Screen.n, model.n + 1)
            ),
            Actions.SELECT.then(lambda _, n: State.set(Screen.selected, n)),
            Actions.TICK.then(lambda _, n: State.set(Screen.tick, n)),
        ),
        lambda model: VStack(
            Button("Swap", onclick=Actions.SWAP, props={"id": "swap"}),
            View.forward(Screen.pair, child, Actions.SELECT.bind(model.n)),
            Text("selected=" + model.selected + ",tick=" + model.tick, props={"id": "values"}),
        ),
        subscriptions=lambda model: Sub.interval("clock", model.delay, Actions.TICK.bind(model.n)),
    )
    # Drive the original timer synchronously so a restart cannot hide a stale callback.
    clock = "<script>const timers = []; window.setInterval = fn => timers.push(fn);</script>"
    probe = """<script>
    document.querySelector("#swap").click();
    document.querySelector("#pair").click();
    timers[0]();
    document.title = [document.querySelector("#pair").textContent,
        document.querySelector("#values").textContent, timers.length].join(" ");
    </script>"""
    html = bloom(app).replace("</head>", clock + "</head>").replace("</body>", probe + "</body>")
    assert chromium_title(html) == "x=2,y=1 selected=11,tick=11 1"


class Nested(MsgGroup):
    ADD: Msg[PointerEvent, int] = Msg()
    RESET: Msg[PointerEvent, int] = Msg()


class Outer(MsgGroup):
    CHILD: Msg[Nested, int] = Msg()


def test_child_captures_parent_model_and_message(chromium_title: Callable[[str], str]) -> None:
    def child(prefix: Expr[int], amount: Expr[int]) -> Component[Pair, Nested]:
        reset = Nested.RESET.then(lambda _, delta: State.set(Pair.x, prefix + amount + delta))
        return Component(
            Pair(x=2, y=0),
            lambda pair: Nested.cases(
                Nested.ADD.then(lambda _, delta: State.set(Pair.x, pair.x + prefix + amount + delta)),
                reset,
            ),
            lambda pair: VStack(
                Button("parent=" + prefix + " child=" + pair.x, onclick=Nested.ADD.bind(3)),
                Button("Reset", onclick=Nested.RESET.bind(1), props={"id": "reset"}),
            ),
        )

    app = Component(
        Screen(pair=Pair(x=2, y=0), n=10, delay=0, selected=5, tick=0),
        lambda model: Outer.cases(
            Outer.CHILD.then(
                lambda _, amount: Update.forward(Screen.pair, child(model.n, amount), Outer.CHILD.bind(model.selected))
            )
        ),
        lambda model: View.forward(Screen.pair, child(model.n, model.selected), Outer.CHILD.bind(model.selected)),
    )
    probe = """<script>
    const text = () => document.querySelector("button").textContent;
    const before = text();
    document.querySelector("button").click();
    const added = text();
    document.querySelector("#reset").click();
    document.title = [before, added, text()].join(" -> ");
    </script>"""
    assert (
        chromium_title(bloom(app).replace("</body>", probe + "</body>"))
        == "parent=10 child=2 -> parent=10 child=20 -> parent=10 child=16"
    )


class Price(Model):
    amount: State[int]

    @property
    def doubled(self) -> Expr[int]:
        return self.amount + self.amount


class ListScreen(Model):
    prices: State[list[Price]]
    clicked: State[str | None]
    ticked: State[str | None]


class Ignore(MsgGroup):
    CLICK: Msg[None] = Msg()
    TICK: Msg[None] = Msg()


def test_computed_values_and_ignored_events_in_browser(chromium_title: Callable[[str], str]) -> None:
    empty: Expr[Sequence[Price]] = array([])
    app = Component(
        ListScreen(prices=[Price(amount=4)], clicked="waiting", ticked="waiting"),
        lambda _: Ignore.cases(
            Ignore.CLICK.then(lambda event: State.set(ListScreen.clicked, event)),
            Ignore.TICK.then(lambda event: State.set(ListScreen.ticked, event)),
        ),
        lambda model: VStack(
            Button("Click", onclick=Ignore.CLICK),
            Text(
                "value="
                + Cond.when(False, empty, model.prices)[0].doubled
                + "/"
                + Array.concat(empty, model.prices)[0].doubled,
                props={"id": "prices"},
            ),
            Text(
                Cond.when(Cond.equal(model.clicked, None), "null", "other")
                + Cond.when(Cond.equal(model.ticked, None), "null", "other"),
                props={"id": "events"},
            ),
        ),
        subscriptions=lambda _: Sub.interval("clock", 1000, Ignore.TICK),
    )
    clock = "<script>window.setInterval = fn => {window.tick = fn; return 1}</script>"
    probe = """<script>
    document.querySelector("button").click();
    window.tick();
    document.title = document.querySelector("#prices").textContent + " " + document.querySelector("#events").textContent;
    </script>"""
    html = bloom(app).replace("</head>", clock + "</head>").replace("</body>", probe + "</body>")
    assert chromium_title(html) == "value=8/8 nullnull"
