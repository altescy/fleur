# pyright: reportUnnecessaryTypeIgnoreComment=error
"""Check that a component's initial model, update and view agree on one model type."""

from typing import assert_type

from fleur import Component, Expr, Model, Msg, MsgGroup, State, Update, View
from fleur.core import PointerEvent
from fleur.ui import Button, Text


class Counter(Model):
    count: State[int]


class Profile(Model):
    name: State[str]


class Special(Counter):
    extra: State[str]


def tuple_indices(pair: Expr[tuple[Special, Counter]], mixed: Expr[tuple[int, Profile, str]], index: Expr[int]) -> None:
    assert_type(pair[0], Special)
    assert_type(pair[1], Counter)
    assert_type(pair[-2].extra, Expr[str])
    assert_type(pair[-1], Counter)
    assert_type(pair[index].count, Expr[int])
    assert_type(mixed[0], Expr[int])
    assert_type(mixed[1], Profile)
    assert_type(mixed[-1], Expr[str])
    _ = pair[1].extra  # pyright: ignore[reportAttributeAccessIssue]


class Actions(MsgGroup):
    INC: Msg[PointerEvent] = Msg()


class Mixed(MsgGroup):
    NOOP: Msg[None] = Msg()
    SET: Msg[None] = Msg()


def unchanged_first(model: Counter) -> Update[Counter, Mixed]:
    return Mixed.cases(Mixed.NOOP.then(State.unchanged()), Mixed.SET.then(State.set(Counter.count, 1)))


def unchanged_in_combination(model: Counter) -> Update[Counter, Actions]:
    return Actions.cases(Actions.INC.then(State.unchanged() & State.set(Counter.count, 1)))


def wrong_combination(model: Counter) -> Update[Counter, Actions]:
    return Actions.cases(Actions.INC.then(State.unchanged() & State.set(Profile.name, "x")))  # pyright: ignore[reportReturnType]


def foreign_after_unchanged(model: Counter) -> Update[Counter, Mixed]:
    return Mixed.cases(Mixed.NOOP.then(State.unchanged()), Mixed.SET.then(State.set(Profile.name, "x")))  # pyright: ignore[reportReturnType]


def foreign_before_unchanged(model: Counter) -> Update[Counter, Mixed]:
    return Mixed.cases(Mixed.SET.then(State.set(Profile.name, "x")), Mixed.NOOP.then(State.unchanged()))  # pyright: ignore[reportReturnType]


def counter_update(model: Counter) -> Update[Counter, Actions]:
    return Actions.cases(Actions.INC.then(State.set(Counter.count, model.count + 1)))


def profile_update(model: Profile) -> Update[Profile, Actions]:
    return Actions.cases(Actions.INC.then(State.set(Profile.name, "x")))


def counter_view(model: Counter) -> View[Counter, Actions]:
    return Button("+", onclick=Actions.INC)


def examples() -> None:
    Component(Counter(count=0), counter_update, counter_view)
    Component(Counter(count=0), counter_update, lambda model: Text("leaf views fit any model"))
    Component(init=Counter(count=0), update=counter_update, view=counter_view)
    Component(Profile(name=""), counter_update, lambda model: Text("x"))  # pyright: ignore[reportArgumentType]
    Component(Profile(name=""), profile_update, counter_view)  # pyright: ignore[reportArgumentType]


def inferred_types() -> None:
    """A component's model and message group come from its initial model and its update."""
    counter_app: Component[Counter, Actions] = Component(Counter(count=0), counter_update, counter_view)
    keyword_app: Component[Counter, Actions] = Component(
        init=Counter(count=0), update=counter_update, view=lambda model: Button("+", onclick=Actions.INC)
    )
    wrong_app: Component[Profile, Actions] = Component(Counter(count=0), counter_update, counter_view)  # pyright: ignore[reportAssignmentType]
    print(counter_app, keyword_app, wrong_app)


def foreign_update(model: Counter) -> Update[Counter, Actions]:
    """A case may only set fields of the model its update reads."""
    return Actions.cases(Actions.INC.then(State.set(Profile.name, "x")))  # pyright: ignore[reportReturnType]


def field_is_not_a_value() -> None:
    """A field names where to write; a value is read from the model that a view or update receives."""
    Text(Counter.count)  # pyright: ignore[reportArgumentType]
    _ = Counter.count + 1  # pyright: ignore[reportOperatorIssue]


def missing_model_attribute(model: Counter) -> View[Counter, Actions]:
    """Only declared fields can be read from the model."""
    return Text(model.missing)  # pyright: ignore[reportAttributeAccessIssue]
