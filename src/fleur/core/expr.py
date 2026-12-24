from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, Literal, ParamSpec, TypeVar, cast, get_args, overload

from fleur.js.ast import (
    ESTreeArrayExpression,
    ESTreeBinaryExpression,
    ESTreeExpression,
    ESTreeMemberExpression,
    ESTreeUnaryExpression,
)
from fleur.js.builder import call, json_expr, member_expr, object_expr
from fleur.types import ICompilable

from ._refs import ValueType, value_ref, value_type
from .function import Function
from .types import FleurValue, FleurValueT, FleurValueT_co, KeyT, ModelT

if TYPE_CHECKING:
    from .model import Model


_A = TypeVar("_A", bound=FleurValue)
_B = TypeVar("_B", bound=FleurValue)
_C = TypeVar("_C", bound=FleurValue)
_P = ParamSpec("_P")


def _needs_binding(value: object) -> bool:
    """Does compilation require a type from the destination?"""
    from .model import Model

    if isinstance(value, (Function, _DeferredExpr)):
        return True
    if isinstance(value, Model):
        return bool(getattr(type(value), "__parameters__", ()))
    if isinstance(value, Mapping):
        return any(_needs_binding(item) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, str):
        return any(_needs_binding(item) for item in value)
    return False


@dataclass(frozen=True)
class _Resolved:
    ast: ESTreeExpression
    kind: ValueType


def _resolve_value(value: FleurValue | ICompilable, expected: ValueType) -> _Resolved:
    """Resolve once, preserving the signature learned while building the AST."""
    if isinstance(value, _DeferredExpr):
        return value.build(expected)
    if isinstance(value, Function):
        signature = expected.present()
        params = signature.function_parameters()
        if params is not None:
            compiled = value._for_params(*params, returns=signature.args[-1])
            kind = ValueType.function(compiled.parameters or params, compiled.result_type.complete(signature.args[-1]))
            return _Resolved(compiled.ast, kind)
    return _Resolved(ensure_expr(value, expected=expected), value_type(value).complete(expected))


def ensure_expr(value: FleurValue | ICompilable, *, expected: ValueType | None = None) -> "ESTreeExpression":
    from .model import Model

    if isinstance(value, ESTreeExpression):
        return value
    if isinstance(value, _DeferredExpr):
        return value.build(expected or value._value_type).ast
    if isinstance(value, Model) and expected is not None:
        return value._for_field(expected).__compile__()
    if isinstance(value, Function) and expected is not None:
        kind = expected.present()
        params = kind.function_parameters()
        if params is not None:
            return value._for_params(*params, returns=kind.args[-1]).ast
    if isinstance(value, ICompilable):
        node = value.__compile__()
        assert isinstance(node, ESTreeExpression), (
            f"Expected ICompilable to compile to ESTreeExpression, got {type(node)}"
        )
        return node
    if isinstance(value, (Mapping, Sequence)) and not isinstance(value, str):
        return _compile_collection(value, expected)
    return json_expr(value)


def _invoke(callee: FleurValue | Expr[FleurValue], values: tuple[_Element, ...]) -> _Resolved:
    kind = value_type(callee)
    if kind.function_parameters() is None:
        kind = ValueType.function(tuple(value_type(arg) for arg in values), ValueType())
    resolved = _resolve_value(callee, kind)
    params = resolved.kind.function_parameters()
    args = (
        ensure_expr(value, expected=params[i] if params and i < len(params) else None) for i, value in enumerate(values)
    )
    return _Resolved(call(resolved.ast, *args), resolved.kind.args[-1] if params is not None else ValueType())


def _arithmetic_type(left: ValueType, right: ValueType, *, addition: bool = False) -> ValueType:
    if addition:
        if str in (left.origin, right.origin):
            return ValueType(str)
        if any(part.origin not in (int, float) for kind in (left, right) for part in kind.options()):
            return ValueType()
    if left.origin is right.origin is int:
        return ValueType(int)
    return ValueType.of(int | float)


class Expr(Generic[FleurValueT_co], ICompilable[ESTreeExpression]):
    _kind: ValueType | None = None

    @property
    def _value_type(self) -> ValueType:
        if self._kind is None:
            args = get_args(getattr(self, "__orig_class__", None))
            self._kind = ValueType.of(args[0]) if args else ValueType()
        return self._kind

    def __init__(self, expr: ESTreeExpression) -> None:
        self._expr = expr

    @classmethod
    def _typed(cls, expr: ESTreeExpression, kind: ValueType) -> Expr[FleurValueT_co]:
        ref = cls(expr)
        ref._kind = kind
        return ref

    @classmethod
    def _compose(
        cls, kind: ValueType, build: Callable[[ValueType], _Resolved], *inputs: object
    ) -> Expr[FleurValueT_co]:
        """Carry the expected type back through operations on deferred inputs."""
        if any(_needs_binding(source) for source in inputs):
            return _DeferredExpr(kind, build)
        resolved = build(kind)
        return cls._typed(resolved.ast, resolved.kind)

    def __compile__(self) -> ESTreeExpression:
        return self._expr

    def __bool__(self) -> bool:
        raise TypeError(
            "Fleur Expr cannot be used as a Python boolean; use Cond.when(condition, consequent, alternate)"
        )

    def __format__(self, format_spec: str) -> str:
        raise TypeError(
            "Fleur Expr cannot be formatted into a Python string, which is built before the page runs; "
            'join text with `+`, as in "Count: " + model.count'
        )

    #
    # Binary operators
    #

    @overload
    def __add__(self: "Expr[int]", other: "int | Expr[int]") -> "Expr[int]": ...
    @overload
    def __add__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[int | float]": ...
    @overload
    def __add__(self: "Expr[str]", other: "int | float | str | Expr[int | float | str]") -> "Expr[str]": ...
    def __add__(self, other: "FleurValue | Expr[FleurValue]") -> "Expr[FleurValue]":
        expr = ESTreeBinaryExpression(operator="+", left=self.__compile__(), right=ensure_expr(other))
        return Expr._typed(expr, _arithmetic_type(self._value_type, value_type(other), addition=True))

    @overload
    def __radd__(self: "Expr[int]", other: "int | Expr[int]") -> "Expr[int]": ...
    @overload
    def __radd__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[int | float]": ...
    @overload
    def __radd__(self: "Expr[str]", other: "int | float | str | Expr[int | float | str]") -> "Expr[str]": ...
    @overload
    def __radd__(self: "Expr[int | float]", other: str) -> "Expr[str]": ...
    def __radd__(self, other: "FleurValue | Expr[FleurValue]") -> "Expr[FleurValue]":
        expr = ESTreeBinaryExpression(operator="+", left=ensure_expr(other), right=self.__compile__())
        return Expr._typed(expr, _arithmetic_type(value_type(other), self._value_type, addition=True))

    @overload
    def __sub__(self: "Expr[int]", other: "int | Expr[int]") -> "Expr[int]": ...
    @overload
    def __sub__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[int | float]": ...
    def __sub__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[int | float]":
        expr = ESTreeBinaryExpression(operator="-", left=self.__compile__(), right=ensure_expr(other))
        return Expr._typed(expr, _arithmetic_type(self._value_type, value_type(other)))

    def __mul__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[int | float]":
        expr = ESTreeBinaryExpression(operator="*", left=self.__compile__(), right=ensure_expr(other))
        return Expr._typed(expr, _arithmetic_type(self._value_type, value_type(other)))

    def __truediv__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[int | float]":
        return Expr[int | float](
            ESTreeBinaryExpression(operator="/", left=self.__compile__(), right=ensure_expr(other))
        )

    def __mod__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[int | float]":
        expr = ESTreeBinaryExpression(operator="%", left=self.__compile__(), right=ensure_expr(other))
        return Expr._typed(expr, _arithmetic_type(self._value_type, value_type(other)))

    @overload
    def __lt__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[bool]": ...
    @overload
    def __lt__(self: "Expr[str]", other: "str | Expr[str]") -> "Expr[bool]": ...
    @overload
    def __lt__(self: "Expr[list[Any]]", other: "list[Any] | Expr[list[Any]]") -> "Expr[bool]": ...
    def __lt__(self, other: "FleurValue | Expr[FleurValue]") -> "Expr[bool]":
        return Expr[bool](ESTreeBinaryExpression(operator="<", left=self.__compile__(), right=ensure_expr(other)))

    @overload
    def __le__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[bool]": ...
    @overload
    def __le__(self: "Expr[str]", other: "str | Expr[str]") -> "Expr[bool]": ...
    @overload
    def __le__(self: "Expr[list[Any]]", other: "list[Any] | Expr[list[Any]]") -> "Expr[bool]": ...
    def __le__(self, other: "FleurValue | Expr[FleurValue]") -> "Expr[bool]":
        return Expr[bool](ESTreeBinaryExpression(operator="<=", left=self.__compile__(), right=ensure_expr(other)))

    @overload
    def __gt__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[bool]": ...
    @overload
    def __gt__(self: "Expr[str]", other: "str | Expr[str]") -> "Expr[bool]": ...
    @overload
    def __gt__(self: "Expr[list[Any]]", other: "list[Any] | Expr[list[Any]]") -> "Expr[bool]": ...
    def __gt__(self, other: "FleurValue | Expr[FleurValue]") -> "Expr[bool]":
        return Expr[bool](ESTreeBinaryExpression(operator=">", left=self.__compile__(), right=ensure_expr(other)))

    @overload
    def __ge__(self: "Expr[int | float]", other: "int | Expr[int | float]") -> "Expr[bool]": ...
    @overload
    def __ge__(self: "Expr[str]", other: "str | Expr[str]") -> "Expr[bool]": ...
    @overload
    def __ge__(self: "Expr[list[Any]]", other: "list[Any] | Expr[list[Any]]") -> "Expr[bool]": ...
    def __ge__(self, other: "FleurValue | Expr[FleurValue]") -> "Expr[bool]":
        return Expr[bool](ESTreeBinaryExpression(operator=">=", left=self.__compile__(), right=ensure_expr(other)))

    #
    # Unary operators
    #

    def __neg__(self: "Expr[int | float]") -> "Expr[int | float]":
        return Expr._typed(
            ESTreeUnaryExpression(operator="-", argument=self.__compile__(), prefix=True), self._value_type
        )

    def __pos__(self: "Expr[int | float]") -> "Expr[int | float]":
        return self

    def __invert__(self: "Expr[int]") -> "Expr[int]":
        return Expr[int](ESTreeUnaryExpression(operator="~", argument=self.__compile__(), prefix=True))

    #
    # Indexing and member access
    #

    # A model item is returned as an instance of its model, whose fields read as attributes.
    # Models are also FleurValues, so these overlap the general overloads below; they come first
    # so that the checker picks them for model items, which is the intent.
    # Python has no indexed type operator. Spell out the first and last three
    # positions, keeping the general sequence overloads for dynamic indices.
    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[tuple[ModelT, *tuple[FleurValue, ...]]], key: Literal[0]
    ) -> ModelT: ...
    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[tuple[FleurValue, ModelT, *tuple[FleurValue, ...]]], key: Literal[1]
    ) -> ModelT: ...
    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[tuple[FleurValue, FleurValue, ModelT, *tuple[FleurValue, ...]]], key: Literal[2]
    ) -> ModelT: ...
    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[tuple[*tuple[FleurValue, ...], ModelT]], key: Literal[-1]
    ) -> ModelT: ...
    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[tuple[*tuple[FleurValue, ...], ModelT, FleurValue]], key: Literal[-2]
    ) -> ModelT: ...
    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: Expr[tuple[*tuple[FleurValue, ...], ModelT, FleurValue, FleurValue]], key: Literal[-3]
    ) -> ModelT: ...
    @overload
    def __getitem__(self: Expr[tuple[FleurValueT, *tuple[FleurValue, ...]]], key: Literal[0]) -> Expr[FleurValueT]: ...
    @overload
    def __getitem__(
        self: Expr[tuple[FleurValue, FleurValueT, *tuple[FleurValue, ...]]], key: Literal[1]
    ) -> Expr[FleurValueT]: ...
    @overload
    def __getitem__(
        self: Expr[tuple[FleurValue, FleurValue, FleurValueT, *tuple[FleurValue, ...]]], key: Literal[2]
    ) -> Expr[FleurValueT]: ...
    @overload
    def __getitem__(self: Expr[tuple[*tuple[FleurValue, ...], FleurValueT]], key: Literal[-1]) -> Expr[FleurValueT]: ...
    @overload
    def __getitem__(
        self: Expr[tuple[*tuple[FleurValue, ...], FleurValueT, FleurValue]], key: Literal[-2]
    ) -> Expr[FleurValueT]: ...
    @overload
    def __getitem__(
        self: Expr[tuple[*tuple[FleurValue, ...], FleurValueT, FleurValue, FleurValue]], key: Literal[-3]
    ) -> Expr[FleurValueT]: ...

    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: "Expr[Sequence[ModelT]]", key: int | Expr[int]
    ) -> ModelT: ...

    @overload
    def __getitem__(  # pyright: ignore[reportOverlappingOverload]
        self: "Expr[Mapping[KeyT, ModelT]]", key: KeyT | Expr[KeyT]
    ) -> ModelT: ...

    @overload
    def __getitem__(
        self: "Expr[Sequence[FleurValueT]]",
        key: int | Expr[int],
    ) -> "Expr[FleurValueT]": ...

    @overload
    def __getitem__(
        self: "Expr[Mapping[KeyT, FleurValueT]]",
        key: KeyT | Expr[KeyT],
    ) -> "Expr[FleurValueT]": ...

    def __getitem__(
        self: "Expr[Sequence[FleurValueT] | Mapping[str, FleurValueT]]",
        key: int | str | Expr[int | str],
    ) -> "Expr[FleurValueT] | Model":
        """Read an item or key that is known to exist.

        Like `dict[key]` in Python, the result type assumes the item is present. Use `Object.get`
        or `Array.get` for a lookup that may miss; they return `None` instead. Read a field of a
        model value, such as a list item, as an attribute: `todo.title`.
        """
        index = key if isinstance(key, int) else None
        source = self._value_type
        item = source.item(index)
        prop = ensure_expr(key)

        def build(expected: ValueType) -> _Resolved:
            container = _resolve_value(self, source.with_item(expected, index))
            if (index is None or index < 0) and all(option.origin is tuple for option in source.options()):
                node = call(member_expr(container.ast, "at"), prop)
            else:
                node = ESTreeMemberExpression(object=container.ast, property=prop, computed=True)
            return _Resolved(node, container.kind.item(index).complete(expected))

        if isinstance(self, _DeferredExpr) and item.for_read().model_type is None:
            return _DeferredExpr(item, build)
        return cast("Expr[FleurValueT] | Model", value_ref(item, build(item).ast))

    #
    # Function
    #
    # Preserve the signature for arbitrary positional calls. Python cannot map
    # T -> T | Expr[T] over a variadic tuple, so spell out the lifted forms.
    @overload
    def __call__(self: Expr[Function[[_A], FleurValueT]], a: _A | Expr[_A], /) -> Expr[FleurValueT]: ...
    @overload
    def __call__(
        self: Expr[Function[[_A, _B], FleurValueT]], a: _A | Expr[_A], b: _B | Expr[_B], /
    ) -> Expr[FleurValueT]: ...
    @overload
    def __call__(
        self: Expr[Function[[_A, _B, _C], FleurValueT]], a: _A | Expr[_A], b: _B | Expr[_B], c: _C | Expr[_C], /
    ) -> Expr[FleurValueT]: ...
    @overload
    def __call__(self: Expr[Function[_P, FleurValueT]], *args: _P.args, **kwargs: _P.kwargs) -> Expr[FleurValueT]: ...
    def __call__(self, *args: object, **kwargs: object) -> Expr[FleurValue]:
        if kwargs:
            raise TypeError("JavaScript functions take positional arguments")
        self._check_call(args)
        values = cast(tuple[FleurValue | Expr[FleurValue], ...], args)
        result = _invoke(self, values)
        return Expr._typed(result.ast, result.kind)

    def _check_call(self, args: tuple[object, ...]) -> None:
        self._value_type.require_resolved()
        params = self._value_type.function_parameters()
        if params is None:
            return
        if len(params) != len(args):
            raise TypeError(f"Expected {len(params)} positional argument(s), got {len(args)}")
        for index, (kind, arg) in enumerate(zip(params, args), start=1):
            param = kind.origin
            if param in (int, str, bool, float) and not isinstance(arg, Expr):
                if not isinstance(arg, (int, float) if param is float else param):
                    raise TypeError(f"Argument {index} must be {param.__name__}")


def boolean(value: bool) -> Expr[bool]:
    return Expr[bool](json_expr(value))


def number(value: int | float) -> Expr[int | float]:
    return Expr._typed(json_expr(value), value_type(value))


def string(value: str) -> Expr[str]:
    return Expr[str](json_expr(value))


_Element = FleurValue | Expr[FleurValue]
_Items = Sequence[_Element] | Mapping[str, _Element]


def _compile_collection(items: _Items, expected: ValueType | None) -> ESTreeExpression:
    if isinstance(items, Mapping):
        item = expected.item() if expected else None
        return object_expr((key, ensure_expr(value, expected=item)) for key, value in items.items())
    return ESTreeArrayExpression(
        elements=[
            ensure_expr(elem, expected=expected.item(index) if expected else None) for index, elem in enumerate(items)
        ]
    )


def _snapshot(value: _Element) -> _Element:
    """Copy literal containers recursively while retaining the original callback objects."""
    if isinstance(value, (Mapping, Sequence)) and not isinstance(value, str):
        if not _needs_binding(value):
            return Expr._typed(_compile_collection(value, None), value_type(value))
        return _deferred_collection(value)
    return value


class _DeferredExpr(Expr[FleurValueT_co]):
    """Build a fresh expression for each use site's signature."""

    def __init__(self, kind: ValueType, build: Callable[[ValueType], _Resolved]) -> None:
        self._kind = kind
        self.build = build

    def __compile__(self) -> ESTreeExpression:
        return self.build(self._value_type).ast


class _Argument:
    """Keep inference local to one callback compilation and its input expression."""

    def __init__(self, kind: ValueType, binding: ESTreeExpression) -> None:
        self.kind = kind
        self.binding = binding

    def ref(self) -> Expr[FleurValue] | Model:
        if self.kind.needs_signature():
            return _DeferredExpr(self.kind, self._use)
        return value_ref(self.kind, self.binding)

    def _use(self, expected: ValueType) -> _Resolved:
        self.kind = self.kind.combine_uses(expected)
        return _Resolved(self.binding, expected)


def _deferred_collection(items: _Items) -> _DeferredExpr[FleurValue]:
    frozen: _Items
    if isinstance(items, Mapping):
        frozen = {key: _snapshot(value) for key, value in items.items()}
    else:
        frozen = tuple(_snapshot(value) for value in items)
    kind = value_type(items)

    def build(expected: ValueType) -> _Resolved:
        if isinstance(frozen, Mapping):
            fields = {key: _resolve_value(value, expected.item()) for key, value in frozen.items()}
            ast = object_expr((key, field.ast) for key, field in fields.items())
            return _Resolved(ast, ValueType.merge(*(field.kind for field in fields.values())).mapping())
        if kind.fixed_tuple:
            # A negative index can select a different position in each branch.
            matching = [t for t in expected.options() if t.fixed_tuple and len(t.args) == len(frozen)]
            if matching:
                expected = ValueType.merge(*matching)
        elements = [_resolve_value(elem, expected.item(i)) for i, elem in enumerate(frozen)]
        kinds = tuple(elem.kind for elem in elements)
        result = ValueType(tuple, kinds) if kind.origin is tuple else ValueType.merge(*kinds).sequence()
        return _Resolved(ESTreeArrayExpression(elements=[elem.ast for elem in elements]), result)

    return _DeferredExpr(kind, build)


def array(value: Sequence[FleurValueT | Expr[FleurValueT]]) -> Expr[Sequence[FleurValueT]]:
    if _needs_binding(value):
        return cast(Expr[Sequence[FleurValueT]], _deferred_collection(value))
    return Expr._typed(_compile_collection(value, None), value_type(value))


def record(value: Mapping[str, FleurValueT | Expr[FleurValueT]]) -> Expr[Mapping[str, FleurValueT]]:
    if _needs_binding(value):
        return cast(Expr[Mapping[str, FleurValueT]], _deferred_collection(value))
    return Expr._typed(_compile_collection(value, None), value_type(value))


class ValueRef(Expr[Any]):
    """Fallback for dynamic references without a declared model, including browser event fields."""

    def __getattr__(self, name: str) -> "ValueRef":
        if name.startswith("_"):
            raise AttributeError(name)
        return ValueRef(member_expr(self.__compile__(), name))
