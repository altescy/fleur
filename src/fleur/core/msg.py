from __future__ import annotations

import inspect
from collections.abc import Callable
from copy import copy
from typing import TYPE_CHECKING, Any, Generic, Never, cast, overload

from typing_extensions import Self, TypeVar

from fleur.js.ast import (
    ESTreeExpression,
    ESTreeFunctionBody,
    ESTreeFunctionExpression,
    ESTreeGeneratedIdentifier,
    ESTreeReturnStatement,
)
from fleur.js.builder import ident, json_expr, member_expr, object_expr
from fleur.types import JsonValue

from ._refs import ValueType, field_annotation, value_ref
from .expr import Expr, ValueRef, ensure_expr
from .function import Function
from .model import Model
from .runtime import MESSAGE_CONTEXT, MESSAGE_EVENT, MESSAGE_TYPE, MessageFieldName
from .types import ModelT, MsgGroupT, OptionalContextT, OptionalEventT

_JsonT = TypeVar("_JsonT", bound=JsonValue)
_ContextModelT = TypeVar("_ContextModelT", bound=Model)

if TYPE_CHECKING:
    from .update import CaseValue, Update, _UpdateCase


class _MessageRef(ValueRef):
    """Browser payloads are data. A Python method call must not become an arbitrary JS call."""

    def __getattr__(self, name: str) -> _MessageRef:
        if name.startswith("_"):
            raise AttributeError(name)
        return _MessageRef(member_expr(self.__compile__(), name))

    def _check_call(self, args: tuple[object, ...]) -> Never:
        raise TypeError("Cannot call a method on message data. Use Fleur operations such as String.trim(event.value)")


def _message_ref(binding: ESTreeGeneratedIdentifier, part: MessageFieldName, kind: ValueType) -> Expr[Any] | Model:
    expr = member_expr(binding, part)
    kind = kind.for_read()
    if kind.origin is Function or kind.model_type is not None:
        return value_ref(kind, expr)
    return _MessageRef._typed(expr, kind)


def _checked_case(name: str, value: object) -> "CaseValue[Any, Any]":
    from .update import is_case_value

    if not is_case_value(value):
        raise TypeError(
            f"The case of {name} must return State.set(...), (ModelUpdate, Cmd), or Update.forward(...), "
            f"not {type(value).__name__}"
        )
    return cast("CaseValue[Any, Any]", value)


def _positional_arity(function: Callable[..., object]) -> int:
    """How many arguments `then` passes, matching the overload the checker picks.

    The checker tries `(event)` first, which also fits a function whose further parameters have
    defaults, so only a second required parameter receives the context.
    """
    parameters = inspect.signature(function).parameters.values()
    if any(parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters):
        raise TypeError("then() takes a function of (event) or (event, context), not of *args")
    positional = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    required = [p for p in parameters if p.kind in positional and p.default is inspect.Parameter.empty]
    total = [p for p in parameters if p.kind in positional]
    return 1 if len(required) <= 1 and total else len(required)


class MsgGroup:
    @classmethod
    def cases(
        cls,
        *cases: _UpdateCase[Self, ModelT],
    ) -> "Update[ModelT, Self]":
        """Handle every message of the group, like an exhaustive Elm `case`."""
        from .update import Update

        declared = {name for base in cls.__mro__ for name, value in vars(base).items() if isinstance(value, Msg)}
        missing = sorted(declared - {message.name for message, _ in cases})
        if missing:
            raise ValueError(f"{cls.__name__}.cases() does not handle: {', '.join(missing)}")
        return Update(list(cases))


class GroupedMsg(Model, Generic[MsgGroupT, OptionalEventT, OptionalContextT]):
    group: type[MsgGroupT]
    name: str

    def __init__(
        self,
        group: type[MsgGroupT],
        name: str,
        context_payload: OptionalContextT | Expr[OptionalContextT] | None = None,
    ) -> None:
        self.group = group
        self.name = name
        self._context_payload = context_payload
        self._case_binding: ESTreeGeneratedIdentifier | None = None

    def __hash__(self) -> int:
        return hash((self.group, self.name))

    def bind(self, context: OptionalContextT | Expr[OptionalContextT]) -> "GroupedMsg[MsgGroupT, OptionalEventT, None]":
        """Supply the context, giving a message that an event handler can dispatch as is.

        The context type of a `GroupedMsg` is what a dispatcher still has to provide, so a bound
        message has `None`; its case receives the value as the second argument of `then`.
        """
        # Copying also preserves __orig_class__ on explicitly typed messages.
        bound = copy(self)
        bound._context_payload = context
        return cast("GroupedMsg[MsgGroupT, OptionalEventT, None]", bound)

    @overload
    def then(self, case: CaseValue[ModelT, MsgGroupT]) -> tuple[Self, CaseValue[ModelT, MsgGroupT]]: ...
    @overload
    def then(
        self, case: Callable[[OptionalEventT], CaseValue[ModelT, MsgGroupT]]
    ) -> tuple[Self, CaseValue[ModelT, MsgGroupT]]: ...
    @overload
    def then(
        self: GroupedMsg[MsgGroupT, OptionalEventT, _ContextModelT],
        case: Callable[[OptionalEventT, _ContextModelT], CaseValue[ModelT, MsgGroupT]],
    ) -> tuple[GroupedMsg[MsgGroupT, OptionalEventT, _ContextModelT], CaseValue[ModelT, MsgGroupT]]: ...
    @overload
    def then(
        self, case: Callable[[OptionalEventT, Expr[OptionalContextT]], CaseValue[ModelT, MsgGroupT]]
    ) -> tuple[Self, CaseValue[ModelT, MsgGroupT]]: ...
    # Only the overloads expose payload types. The implementation passes symbolic references
    # for both kinds.
    def then(
        self: GroupedMsg[MsgGroupT, OptionalEventT, Any],
        case: "CaseValue[ModelT, MsgGroupT] | Callable[..., CaseValue[ModelT, MsgGroupT]]",
    ) -> tuple[GroupedMsg[MsgGroupT, OptionalEventT, Any], CaseValue[ModelT, MsgGroupT]]:
        """Handle this message, with what to do or a function of its event and context.

        `then(lambda event: ...)` receives the event, and `then(lambda event, context: ...)` also
        the context given to `bind`. Each case sees only its own message, as in an Elm `case`.
        """
        from .update import is_case_value

        if is_case_value(case):
            return self, cast("CaseValue[ModelT, MsgGroupT]", case)
        if not callable(case) or isinstance(case, Expr):
            raise TypeError(
                f"{self.name}.then() takes State.set(...), (ModelUpdate, Cmd), Update.forward(...), or a function "
                f"of (event) or (event, context) returning one, not {type(case).__name__}"
            )
        arity = _positional_arity(case)
        if arity not in (1, 2):
            raise TypeError(
                f"{self.name}.then() takes a function of (event) or (event, context), not {arity} arguments"
            )
        # The case owns the binding even if built before its component, or inside
        # another case. Reusing the same tagger must not share a lexical binding.
        message = copy(self)
        binding = message._case_binding = ESTreeGeneratedIdentifier()
        event_type, context_type = self._payload_types()
        event = None if event_type.origin is type(None) else _message_ref(binding, MESSAGE_EVENT, event_type)
        result = case(event) if arity == 1 else case(event, _message_ref(binding, MESSAGE_CONTEXT, context_type))
        return message, _checked_case(self.name, result)

    def _payload_types(self) -> tuple[ValueType, ValueType]:
        # GroupedMsg stores the event as seen by then(), so an integer event
        # is Expr[int] here but int on a Msg descriptor.
        explicit = ValueType.of(getattr(self, "__orig_class__", None), owner=self.group)
        if explicit.origin is GroupedMsg and len(explicit.args) >= 2:
            event = explicit.args[1]
            if event.origin is Expr and event.args:
                event = event.args[0]
            context = explicit.args[2] if len(explicit.args) > 2 else ValueType.of(None)
            return event, context
        for base in self.group.__mro__:
            descriptor = vars(base).get(self.name)
            if isinstance(descriptor, Msg):
                annotation = field_annotation(base, self.name)
                group = ValueType.of(self.group)
                args = (
                    group.member_type(base, annotation).args
                    or group.member_type(base, getattr(descriptor, "__orig_class__", None)).args
                )
                return args[0] if args else ValueType.of(None), args[1] if len(args) > 1 else ValueType.of(None)
        raise TypeError(
            f"Cannot determine the event type of {self.group.__qualname__}.{self.name}. "
            "Declare a Msg field or construct GroupedMsg[Group, Event, Context] explicitly."
        )

    def __compile__(self) -> ESTreeExpression:
        event_type, context_type = self._payload_types()
        event = json_expr(None) if event_type.origin is type(None) else ident(MESSAGE_EVENT)
        context_expr: ESTreeExpression = json_expr(None)
        if self._context_payload is not None:
            context_expr = ensure_expr(self._context_payload, expected=context_type)

        return ESTreeFunctionExpression(
            id=None,
            params=[ident(MESSAGE_EVENT)],
            body=ESTreeFunctionBody(
                body=[
                    ESTreeReturnStatement(
                        argument=object_expr(
                            [
                                (MESSAGE_TYPE, json_expr(self.name)),
                                (MESSAGE_EVENT, event),
                                (MESSAGE_CONTEXT, context_expr),
                            ]
                        )
                    )
                ],
            ),
        )


class Msg(Generic[OptionalEventT, OptionalContextT]):
    """Declare a message of a `MsgGroup` with its event and context types."""

    def __set_name__(self, owner: type[MsgGroup], name: str) -> None:
        self._name = name

    def __init__(self) -> None:
        self._name: str | None = None

    # The event type on a grouped message is what its case can read. JSON values
    # are expressions, while structured events and models have their own field types.
    @overload
    def __get__(
        self: Msg[None, OptionalContextT], instance: None, owner: type[MsgGroupT]
    ) -> GroupedMsg[MsgGroupT, None, OptionalContextT]: ...
    @overload
    def __get__(
        self: Msg[_JsonT, OptionalContextT], instance: None, owner: type[MsgGroupT]
    ) -> GroupedMsg[MsgGroupT, Expr[_JsonT], OptionalContextT]: ...
    @overload
    def __get__(
        self, instance: None, owner: type[MsgGroupT]
    ) -> GroupedMsg[MsgGroupT, OptionalEventT, OptionalContextT]: ...
    def __get__(
        self: Msg[Any, OptionalContextT], instance: None, owner: type[MsgGroupT]
    ) -> GroupedMsg[MsgGroupT, Any, OptionalContextT]:
        del instance
        if self._name is None:
            raise AttributeError("Msg descriptor is not initialized")
        return GroupedMsg(owner, self._name)
