from typing import Any, Generic, TypeVar, cast

import pytest

from fleur import Expr, Model, ModelUpdate, Msg, MsgGroup, State, String, Sub, emit
from fleur.core import GroupedMsg, InputEvent
from fleur.core.function import Function, function
from fleur.core.model import model_ref
from fleur.js.builder import ident


class Payload(Model):
    title: State[str]

    @property
    def trimmed(self) -> Expr[str]:
        return String.trim(self.title)


class Page(Model):
    title: State[str]
    picked: State[int]
    flag: State[bool]


class Replies(MsgGroup):
    LOADED: Msg[Payload] = Msg()
    PICKED: Msg[Payload, int] = Msg()
    TOGGLED: Msg[None] = Msg()


class SampleMsg(MsgGroup):
    LOADED = Msg[dict[str, object]]()


class Edits(MsgGroup):
    EDIT: Msg[InputEvent, str] = Msg()
    COPY: Msg[Payload, Payload] = Msg()


T = TypeVar("T", bound=Model)


class GenericEdits(MsgGroup, Generic[T]):
    APPLY: Msg[T, Function[[T], str]] = Msg()


class PayloadEdits(GenericEdits[Payload]):
    pass


def test_inherited_message_specializes_event_and_context() -> None:
    read: Function[[Payload], str] = function(lambda payload: payload.trimmed)
    assert ".title.trim()" in emit(PayloadEdits.APPLY.bind(read).__compile__())
    update = PayloadEdits.cases(PayloadEdits.APPLY.then(lambda event: State.set(Page.title, event.trimmed)))
    assert ".event.title.trim()" in emit(update.__compile__())


class TestMsg:
    def test_grouped_msg_compiles_to_message_builder_function(self) -> None:
        source = emit(SampleMsg.LOADED.__compile__())

        assert 'type: "LOADED"' in source
        assert "event" in source

    def test_bound_context_compiles_into_the_message(self) -> None:
        source = emit(Replies.PICKED.bind(3).__compile__())

        assert "context: 3" in source


class TestThenArity:
    def test_model_properties_in_both_arguments(self) -> None:
        update = Edits.cases(
            Edits.EDIT.then(State.unchanged()),
            Edits.COPY.then(lambda event, context: State.set(Page.title, event.trimmed + context.trimmed)),
        )
        source = emit(update.__compile__())
        assert ".event.title.trim()" in source
        assert ".context.title.trim()" in source

    def test_invalid_python_calls_fail_during_compilation(self) -> None:
        with pytest.raises(TypeError, match="String.trim"):
            Edits.EDIT.then(lambda event: State.set(Page.title, cast(Any, event.value).strip()))
        with pytest.raises(TypeError, match="String.trim"):
            Edits.EDIT.then(lambda _, context: State.set(Page.title, cast(Any, context).strip()))

    def test_one_argument_case_receives_the_event(self) -> None:
        update = Replies.cases(
            Replies.LOADED.then(lambda event: State.set(Page.title, event.title)),
            Replies.PICKED.then(State.unchanged()),
            Replies.TOGGLED.then(State.unchanged()),
        )

        source = emit(update.__compile__())

        assert ".event.title" in source

    def test_event_fields_support_operators_in_javascript(self) -> None:
        # The event is an expression, so `+` builds JavaScript instead of failing.
        update = Replies.cases(
            Replies.LOADED.then(lambda event: State.set(Page.title, event.title + "!")),
            Replies.PICKED.then(State.unchanged()),
            Replies.TOGGLED.then(State.unchanged()),
        )

        assert '.event.title+"!")' in emit(update.__compile__())

    def test_two_argument_case_receives_the_event_and_context(self) -> None:
        update = Replies.cases(
            Replies.LOADED.then(State.unchanged()),
            Replies.PICKED.then(
                lambda event, context: State.set(Page.picked, context) & State.set(Page.title, event.title)
            ),
            Replies.TOGGLED.then(State.unchanged()),
        )

        source = emit(update.__compile__())

        assert ".context" in source
        assert ".event" in source

    def test_defaulted_second_parameter_receives_only_the_event(self) -> None:
        default = object()
        received: list[bool] = []

        def case(event: Payload, extra: object = default) -> ModelUpdate[Page]:
            received.append(extra is default)
            return State.set(Page.title, event.title)

        update = Replies.cases(
            Replies.LOADED.then(case),
            Replies.PICKED.then(State.unchanged()),
            Replies.TOGGLED.then(State.unchanged()),
        )
        emit(update.__compile__())

        assert received == [True]

    def test_varargs_case_is_rejected(self) -> None:
        def case(*args: Any) -> ModelUpdate[Page]:
            return State.unchanged()

        with pytest.raises(TypeError, match=r"not of \*args"):
            Replies.LOADED.then(case)

    def test_expression_is_rejected_as_a_case(self) -> None:
        # An expression is callable as a JavaScript function, but it is not a case.
        page = model_ref(Page, ident("model"))

        with pytest.raises(TypeError, match=r"PICKED\.then\(\) takes State\.set.*not Expr"):
            Replies.PICKED.then(cast(Any, page.picked + 1))

    def test_function_must_return_a_case(self) -> None:
        with pytest.raises(TypeError, match=r"The case of LOADED must return State\.set.*not Expr"):
            Replies.LOADED.then(cast(Any, lambda event: event.title))


class Toggles(MsgGroup):
    OPEN: Msg[None] = Msg()
    CLOSE: Msg[None] = Msg()


class Flags(Model):
    open: State[bool]


def test_cases_must_handle_every_message_of_the_group() -> None:
    with pytest.raises(ValueError, match=r"Toggles.cases\(\) does not handle: CLOSE"):
        Toggles.cases(Toggles.OPEN.then(State.set(Flags.open, True)))


def test_unchanged_handles_a_message_without_a_state_change() -> None:
    update = Toggles.cases(Toggles.OPEN.then(State.set(Flags.open, True)), Toggles.CLOSE.then(State.unchanged()))
    assert '"CLOSE"' in emit(update.__compile__())


class Transforms(MsgGroup):
    APPLY: Msg[InputEvent, Function[[int], int]] = Msg()


def test_function_context_is_callable() -> None:
    transform = Expr[Function[[int], int]](ident("Math.abs"))
    assert "context: Math.abs" in emit(Transforms.APPLY.bind(transform).__compile__())
    model = model_ref(Page, ident("model"))
    update = Transforms.cases(Transforms.APPLY.then(lambda _, fn: State.set(Page.picked, fn(model.picked))))
    assert ".context(model.picked)" in emit(update.__compile__())


def test_function_context_rejects_invalid_literal_arguments() -> None:
    with pytest.raises(TypeError, match="Expected 1"):
        Transforms.APPLY.then(lambda _, fn: State.set(Page.picked, cast(Any, fn)("bad", None)))
    with pytest.raises(TypeError, match="must be int"):
        Transforms.APPLY.then(lambda _, fn: State.set(Page.picked, cast(Any, fn)("bad")))


def test_ignored_event_is_none_in_the_case_and_null_in_the_builder() -> None:
    seen: list[None] = []

    def on_open(event: None) -> ModelUpdate[Flags]:
        seen.append(event)
        return State.set(Flags.open, event is None)

    Toggles.OPEN.then(on_open)
    assert seen == [None]
    assert "event: null" in emit(Toggles.OPEN.__compile__())
    assert "event: event" in emit(Edits.EDIT.bind("ctx").__compile__())


class Dynamic(MsgGroup):
    pass


def test_direct_message_preserves_its_event_and_bound_context() -> None:
    tick = GroupedMsg[Dynamic, Expr[int], None](Dynamic, "tick")
    assert "event: event" in emit(Sub.interval("clock", 100, tick).__compile__())
    update = Dynamic.cases(tick.then(lambda value: State.set(Page.picked, value)))
    assert ".event" in emit(update.__compile__())
    tagged = GroupedMsg[Dynamic, Expr[int], Payload](Dynamic, "tagged")
    bound = tagged.bind(Payload(title="one"))
    assert "event: event" in emit(Sub.interval("bound", 100, bound).__compile__())
    case = tagged.then(lambda _, payload: State.set(Page.title, payload.trimmed))
    assert ".context.title.trim()" in emit(Dynamic.cases(case).__compile__())


def test_unknown_direct_message_and_explicit_none_are_distinct() -> None:
    ignore = GroupedMsg[Dynamic, None, None](Dynamic, "ignore")
    assert "event: null" in emit(ignore.__compile__())
    with pytest.raises(TypeError, match="Dynamic.unknown"):
        GroupedMsg(Dynamic, "unknown").__compile__()
