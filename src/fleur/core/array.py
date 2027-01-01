from collections.abc import Callable, Sequence
from typing import TypeVar, overload

from fleur.js.ast import ESTreeLogicalExpression
from fleur.js.builder import call, literal, member_expr

from ._refs import ValueType, value_type
from .expr import Expr, _DeferredExpr, _resolve_value, _Resolved, _snapshot, ensure_expr
from .expr import array as array_literal
from .function import Function, _compile, _prepare, function
from .model import Model
from .runtime import runtime_call
from .types import FleurValueT, FleurValueU

_SortKeyT = TypeVar("_SortKeyT", int, float, str)
# A model item is passed to callbacks as an instance of its model.
_ItemModelT = TypeVar("_ItemModelT", bound=Model)
# The implementations accept either form of callback; the overloads above are the contract.
_ItemT = TypeVar("_ItemT")


class Array:
    @staticmethod
    def get(array: Expr[Sequence[FleurValueT]], index: int | Expr[int]) -> Expr[FleurValueT | None]:
        """Read an item that may be out of range, counting negative indices from the end.

        `array[index]` assumes that the item exists. This returns `None` outside the array.
        """
        position = index if isinstance(index, int) else None

        def build(expected: ValueType) -> _Resolved:
            source = _resolve_value(array, array._value_type.with_item(expected.present(), position))
            item = call(member_expr(source.ast, "at"), ensure_expr(index))
            ast = ESTreeLogicalExpression(operator="??", left=item, right=literal(None))
            return _Resolved(ast, source.kind.item(position))

        return Expr._compose(array._value_type.item(position), build, array)

    @staticmethod
    def length(array: Expr[Sequence[FleurValueT]]) -> Expr[int]:
        """Read the number of items in a browser array."""
        return Expr[int](member_expr(array.__compile__(), "length"))

    @staticmethod
    def join(array: Expr[Sequence[str]], separator: str | Expr[str] = ",") -> Expr[str]:
        """Join a browser array of strings with a separator."""
        return Expr[str](call(member_expr(array.__compile__(), "join"), ensure_expr(separator)))

    @overload
    @staticmethod
    def sum(array: Expr[Sequence[int]]) -> Expr[int]: ...

    @overload
    @staticmethod
    def sum(array: Expr[Sequence[int | float]]) -> Expr[int | float]: ...

    @staticmethod
    def sum(array: Expr[Sequence[int | float]]) -> Expr[int | float]:
        """Add the numbers in a browser array, using zero for an empty array."""

        def add(total: Expr[int | float], value: Expr[int | float]) -> Expr[int | float]:
            return total + value

        return Expr(call(member_expr(array.__compile__(), "reduce"), function(add).ast, literal(0)))

    @overload
    @staticmethod
    def map(
        array: "Expr[Sequence[_ItemModelT]]",
        fn: Callable[[_ItemModelT], FleurValueU | Expr[FleurValueU]],
    ) -> "Expr[Sequence[FleurValueU]]": ...

    @overload
    @staticmethod
    def map(
        array: "Expr[Sequence[FleurValueT]]",
        fn: Function[[Expr[FleurValueT]], FleurValueU] | Callable[[Expr[FleurValueT]], FleurValueU | Expr[FleurValueU]],
    ) -> "Expr[Sequence[FleurValueU]]": ...

    @staticmethod
    def map(
        array: "Expr[Sequence[FleurValueT]]",
        fn: Function[[Expr[FleurValueT]], FleurValueU] | Callable[[_ItemT], FleurValueU | Expr[FleurValueU]],
    ) -> "Expr[Sequence[FleurValueU]]":
        """Transform each item. A model item is passed as the model, so read its fields as `item.title`."""
        prepared = _prepare(fn, array._value_type.item())

        def build(expected: ValueType) -> _Resolved:
            callback = prepared.finish(expected.item())
            inputs = callback.parameters[0].sequence() if callback.parameters else array._value_type
            source = ensure_expr(array, expected=inputs)
            return _Resolved(call(member_expr(source, "map"), callback.ast), callback.result_type.sequence())

        kind = prepared.result_type.sequence()
        if kind.needs_signature():
            return _DeferredExpr(kind, build)
        resolved = build(kind)
        return Expr._typed(resolved.ast, resolved.kind)

    @overload
    @staticmethod
    def filter(
        array: "Expr[Sequence[_ItemModelT]]",
        fn: Callable[[_ItemModelT], bool | Expr[bool]],
    ) -> "Expr[Sequence[_ItemModelT]]": ...

    @overload
    @staticmethod
    def filter(
        array: "Expr[Sequence[FleurValueT]]",
        fn: Function[[Expr[FleurValueT]], bool] | Callable[[Expr[FleurValueT]], bool | Expr[bool]],
    ) -> "Expr[Sequence[FleurValueT]]": ...

    @staticmethod
    def filter(
        array: "Expr[Sequence[FleurValueT]]",
        fn: Function[[Expr[FleurValueT]], bool] | Callable[[_ItemT], bool | Expr[bool]],
    ) -> "Expr[Sequence[FleurValueT]]":
        """Keep the items for which the predicate holds. A model item is passed as the model."""
        item = array._value_type.item()
        callback = _compile(fn, item)
        used = callback.parameters[0] if callback.parameters else item

        def build(expected: ValueType) -> _Resolved:
            source = _resolve_value(array, used.combine_uses(expected.item()).sequence())
            return _Resolved(call(member_expr(source.ast, "filter"), callback.ast), source.kind.item().sequence())

        return Expr._compose(item.sequence(), build, array)

    @overload
    @staticmethod
    def sort_by(
        array: "Expr[Sequence[_ItemModelT]]",
        key: Callable[[_ItemModelT], _SortKeyT | Expr[_SortKeyT]],
        *,
        descending: bool | Expr[bool] = False,
    ) -> "Expr[Sequence[_ItemModelT]]": ...

    @overload
    @staticmethod
    def sort_by(
        array: Expr[Sequence[FleurValueT]],
        key: Function[[Expr[FleurValueT]], _SortKeyT] | Callable[[Expr[FleurValueT]], _SortKeyT | Expr[_SortKeyT]],
        *,
        descending: bool | Expr[bool] = False,
    ) -> Expr[Sequence[FleurValueT]]: ...

    @staticmethod
    def sort_by(
        array: Expr[Sequence[FleurValueT]],
        key: Function[[Expr[FleurValueT]], _SortKeyT] | Callable[[_ItemT], _SortKeyT | Expr[_SortKeyT]],
        *,
        descending: bool | Expr[bool] = False,
    ) -> Expr[Sequence[FleurValueT]]:
        """Return a stable sorted copy using a numeric or string key evaluated once per item."""
        item = array._value_type.item()
        selector = _compile(key, item)
        used = selector.parameters[0] if selector.parameters else item

        def build(expected: ValueType) -> _Resolved:
            source = _resolve_value(array, used.combine_uses(expected.item()).sequence())
            ast = runtime_call(("sortBy",), source.ast, selector.ast, ensure_expr(descending))
            return _Resolved(ast, source.kind.item().sequence())

        return Expr._compose(item.sequence(), build, array)

    @staticmethod
    def includes(
        array: "Expr[Sequence[FleurValueT]]",
        value: FleurValueT | Expr[FleurValueT],
    ) -> "Expr[bool]":
        return Expr[bool](call(member_expr(array.__compile__(), "includes"), ensure_expr(value)))

    @staticmethod
    def update_at(
        array: "Expr[Sequence[FleurValueT]]",
        index: int | Expr[int],
        value: FleurValueT | Expr[FleurValueT],
    ) -> "Expr[Sequence[FleurValueT]]":
        item = _snapshot(value)
        kind = ValueType.merge(array._value_type.item(), value_type(item)).sequence()

        def build(expected: ValueType) -> _Resolved:
            source = _resolve_value(array, expected)
            updated = _resolve_value(item, expected.item())
            ast = call(member_expr(source.ast, "with"), ensure_expr(index), updated.ast)
            return _Resolved(ast, ValueType.merge(source.kind.item(), updated.kind).sequence())

        return Expr._compose(kind, build, array, item)

    @staticmethod
    def concat(
        array: "Expr[Sequence[FleurValueT]]",
        *sequences: Sequence[FleurValueT | Expr[FleurValueT]] | Expr[Sequence[FleurValueT]],
    ) -> "Expr[Sequence[FleurValueT]]":
        sources = tuple(seq if isinstance(seq, Expr) else array_literal(seq) for seq in sequences)
        items = ValueType.merge(array._value_type.item(), *(source._value_type.item() for source in sources))

        def build(expected: ValueType) -> _Resolved:
            first = _resolve_value(array, expected)
            expr = first.ast
            kinds = [first.kind.item()]
            for source in sources:
                resolved = _resolve_value(source, expected)
                expr = call(member_expr(expr, "concat"), resolved.ast)
                kinds.append(resolved.kind.item())
            return _Resolved(expr, ValueType.merge(*kinds).sequence())

        return Expr._compose(items.sequence(), build, array, *sources)
