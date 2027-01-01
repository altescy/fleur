from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar, cast, overload

from fleur.js.ast import (
    ESTreeBinaryExpression,
    ESTreeConditionalExpression,
    ESTreeGeneratedIdentifier,
    ESTreeLogicalExpression,
    ESTreeReturnStatement,
)
from fleur.js.builder import call, function_expr, literal

from ._refs import ValueType, value_ref, value_type
from .expr import Expr, _Argument, _needs_binding, _resolve_value, _Resolved, _snapshot, ensure_expr
from .types import FleurValue, FleurValueT, FleurValueU, ModelT

if TYPE_CHECKING:
    from .model import Model

_PresentT = TypeVar("_PresentT", bound=FleurValue)
# The implementation takes either form of callback; the overloads above are the contract.
_ArgT = TypeVar("_ArgT")


class Cond:
    # Model branches give a model instance, whose fields read as attributes. Models are also
    # FleurValues, so this overlaps the general overload; it comes first so that the checker
    # picks it for models, which is the intent.
    @overload
    @staticmethod
    def when(  # pyright: ignore[reportOverlappingOverload]
        condition: bool | Expr[bool],
        consequent: ModelT,
        alternate: ModelT,
    ) -> ModelT: ...

    # One variable for both branches, so that an expected type such as a `Literal` field solves it
    # and literal branches keep their type; branches of different types still join into a union.
    @overload
    @staticmethod
    def when(
        condition: bool | Expr[bool],
        consequent: FleurValueT | Expr[FleurValueT],
        alternate: FleurValueT | Expr[FleurValueT],
    ) -> "Expr[FleurValueT]": ...

    @staticmethod
    def when(
        condition: bool | Expr[bool],
        consequent: FleurValueT | Expr[FleurValueT],
        alternate: FleurValueT | Expr[FleurValueT],
    ) -> "Expr[FleurValueT] | Model":
        kind = ValueType.merge(value_type(consequent), value_type(alternate))
        test = ensure_expr(condition)
        left = _snapshot(consequent)
        right = _snapshot(alternate)

        def build(expected: ValueType) -> _Resolved:
            yes = _resolve_value(left, expected)
            no = _resolve_value(right, expected)
            ast = ESTreeConditionalExpression(test=test, consequent=yes.ast, alternate=no.ast)
            return _Resolved(ast, ValueType.merge(yes.kind, no.kind))

        if kind.for_read().model_type is None and (_needs_binding(left) or _needs_binding(right)):
            return Expr._compose(kind, build, left, right)
        return cast("Expr[FleurValueT] | Model", value_ref(kind, build(kind).ast))

    # An optional model seen as an instance, such as `HttpError.body` read from an event.
    @overload
    @staticmethod
    def maybe(
        value: "ModelT | None",
        then: Callable[[ModelT], FleurValueT | Expr[FleurValueT]],
        *,
        otherwise: FleurValueU | Expr[FleurValueU] = None,
    ) -> "Expr[FleurValueT | FleurValueU]": ...

    @overload
    @staticmethod
    def maybe(  # pyright: ignore[reportOverlappingOverload]
        value: "Expr[ModelT | None]",
        then: Callable[[ModelT], FleurValueT | Expr[FleurValueT]],
        *,
        otherwise: FleurValueU | Expr[FleurValueU] = None,
    ) -> "Expr[FleurValueT | FleurValueU]": ...

    @overload
    @staticmethod
    def maybe(
        value: "Expr[_PresentT | None]",
        then: Callable[[Expr[_PresentT]], FleurValueT | Expr[FleurValueT]],
        *,
        otherwise: FleurValueU | Expr[FleurValueU] = None,
    ) -> "Expr[FleurValueT | FleurValueU]": ...

    @staticmethod
    def maybe(
        value: "Expr[_PresentT | None] | Model | None",
        then: Callable[[_ArgT], FleurValueT | Expr[FleurValueT]],
        *,
        otherwise: FleurValueU | Expr[FleurValueU] = None,
    ) -> "Expr[FleurValueT | FleurValueU]":
        """Apply `then` to the value when it is present, or give `otherwise` when it is missing.

        Like Haskell's `maybe` or Rust's `map_or`; without `otherwise` it is Rust's `map`, giving
        `None` for a missing value. `then` receives the value without `None`: a model as an instance
        of its model, whose fields read as attributes, and any other value as an expression. Both
        `None` and `undefined` count as missing. The value is evaluated once. `DomAction.maybe` is
        the counterpart for DOM actions.
        """
        present = ESTreeGeneratedIdentifier()
        argument = _Argument(value_type(value).present(), present)
        result = _snapshot(then(cast(_ArgT, argument.ref())))
        fallback = _snapshot(otherwise)
        initial = argument.kind

        def build(expected: ValueType) -> _Resolved:
            argument.kind = initial
            yes = _resolve_value(result, expected.present())
            no = _resolve_value(fallback, expected.present())
            body = ESTreeConditionalExpression(
                test=ESTreeBinaryExpression(operator="!=", left=present, right=literal(None)),
                consequent=yes.ast,
                alternate=no.ast,
            )
            ast = call(
                function_expr([present], ESTreeReturnStatement(body)), ensure_expr(value, expected=argument.kind)
            )
            return _Resolved(ast, ValueType.merge(yes.kind, no.kind))

        kind = ValueType.merge(value_type(result), value_type(fallback))
        return Expr._compose(kind, build, result, fallback)

    @staticmethod
    def some(
        *conditions: bool | Expr[bool],
    ) -> "Expr[bool]":
        if not conditions:
            return Expr[bool](ensure_expr(False))

        expr = ensure_expr(conditions[0])
        for condition in conditions[1:]:
            expr = ESTreeLogicalExpression(operator="||", left=expr, right=ensure_expr(condition))
        return Expr[bool](expr)

    @staticmethod
    def every(
        *conditions: bool | Expr[bool],
    ) -> "Expr[bool]":
        if not conditions:
            return Expr[bool](ensure_expr(True))

        expr = ensure_expr(conditions[0])
        for condition in conditions[1:]:
            expr = ESTreeLogicalExpression(operator="&&", left=expr, right=ensure_expr(condition))
        return Expr[bool](expr)

    @staticmethod
    def equal(
        left: FleurValue | Expr[FleurValue],
        right: FleurValue | Expr[FleurValue],
    ) -> "Expr[bool]":
        """Compare strictly, except that comparing with `None` also matches a missing (`undefined`) value."""
        return Expr[bool](
            ESTreeBinaryExpression(
                operator="==" if left is None or right is None else "===",
                left=ensure_expr(left),
                right=ensure_expr(right),
            )
        )

    @staticmethod
    def not_equal(
        left: FleurValue | Expr[FleurValue],
        right: FleurValue | Expr[FleurValue],
    ) -> "Expr[bool]":
        """Negation of `Cond.equal`, so a missing value also counts as `None`."""
        return Expr[bool](
            ESTreeBinaryExpression(
                operator="!=" if left is None or right is None else "!==",
                left=ensure_expr(left),
                right=ensure_expr(right),
            )
        )
