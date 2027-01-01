import dataclasses
import inspect
import sys
from collections.abc import Callable
from functools import cached_property
from typing import TYPE_CHECKING, Generic, ParamSpec, TypeVar, cast

from fleur.js.ast import (
    ESTreeAssignmentPattern,
    ESTreeFunctionBody,
    ESTreeFunctionExpression,
    ESTreeGeneratedIdentifier,
    ESTreePattern,
    ESTreeReturnStatement,
)

from ._refs import ValueType, _resolve, _UnresolvedAnnotation, value_type
from .types import FleurValue

if TYPE_CHECKING:
    from .expr import Expr


P = ParamSpec("P")
R = TypeVar("R", bound=FleurValue)


@dataclasses.dataclass(frozen=True)
class _Compiled:
    ast: ESTreeFunctionExpression
    result_type: ValueType
    parameters: tuple[ValueType, ...] = ()


class Function(Generic[P, R]):
    def __init__(self, name: str, ast: ESTreeFunctionExpression | Callable[P, "R | Expr[R]"]) -> None:
        self.name = name
        self._source = ast

    @cached_property
    def _compiled(self) -> _Compiled:
        if isinstance(self._source, ESTreeFunctionExpression):
            return _Compiled(self._source, ValueType())
        return _compile(self._source)

    @property
    def ast(self) -> ESTreeFunctionExpression:
        return self._compiled.ast

    def __compile__(self) -> ESTreeFunctionExpression:
        return self.ast

    def _for_params(self, *params: ValueType, returns: ValueType | None = None) -> _Compiled:
        if isinstance(self._source, ESTreeFunctionExpression) or (not params and returns is None):
            return self._compiled
        return _compile(self._source, *params, returns=returns)

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> "Expr[R]":
        from .expr import Expr, _invoke

        if kwargs:
            raise TypeError("JavaScript functions take positional arguments")
        values = cast("tuple[FleurValue | Expr[FleurValue], ...]", args)
        result = _invoke(self, values)
        return Expr._typed(result.ast, result.kind)


def function(fn: Callable[P, "R | Expr[R]"]) -> Function[P, R]:
    """Defer compilation until the caller can supply the parameter types."""
    return Function(fn.__name__, fn)


def _declared_type(annotation: object, fn: Callable[..., object], name: str) -> ValueType:
    from .expr import Expr

    kind = ValueType.of(_resolve(annotation, fn, name), owner=fn)
    return kind.args[0] if kind.origin is Expr and kind.args else kind


@dataclasses.dataclass(frozen=True)
class _Prepared:
    result_type: ValueType
    finish: Callable[[ValueType | None], _Compiled]


def _compile(fn: Callable[..., object], *expected: ValueType, returns: ValueType | None = None) -> _Compiled:
    return _prepare(fn, *expected).finish(returns)


def _prepare(fn: Callable[..., object], *expected: ValueType) -> _Prepared:
    """Run the Python callback once. Its result may need a later use site's signature."""
    from .expr import Expr, _Argument, _needs_binding, _resolve_value, _snapshot, ensure_expr

    if isinstance(fn, Function):
        if isinstance(fn._source, ESTreeFunctionExpression):
            compiled = fn._compiled
            return _Prepared(compiled.result_type, lambda _: compiled)
        return _prepare(fn._source, *expected)

    name = fn.__name__
    if sys.version_info >= (3, 14):
        from annotationlib import Format

        sig = inspect.signature(fn, annotation_format=Format.FORWARDREF)
    else:
        sig = inspect.signature(fn)
    params: list[ESTreePattern] = []
    args: list[_Argument] = []
    for index, param in enumerate(sig.parameters.values()):
        # Let Python supply omitted defaults. In particular, Array.map passes
        # just the item to the DSL callback, never the JS index or source array.
        if index >= len(expected) and param.default is not inspect.Parameter.empty:
            continue
        if param.kind not in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
            raise TypeError(f"Unsupported parameter kind {param.kind} in function {name}")
        kind = expected[index] if index < len(expected) else ValueType()
        if kind.origin is Expr and kind.args:
            kind = kind.args[0]
        if param.annotation is not inspect.Parameter.empty and kind.needs_annotation():
            kind = kind.complete(_declared_type(param.annotation, fn, f"{name}.{param.name}"))
        binding = ESTreeGeneratedIdentifier()
        if param.default is inspect.Parameter.empty:
            params.append(binding)
        else:
            # The same function can be called with and without this argument.
            default = cast("FleurValue | Expr[FleurValue]", param.default)
            params.append(ESTreeAssignmentPattern(binding, ensure_expr(default, expected=kind)))
        args.append(_Argument(kind, binding))
    result = cast("FleurValue | Expr[FleurValue]", fn(*(arg.ref() for arg in args)))
    observed = value_type(result)
    initial = tuple(arg.kind for arg in args)
    frozen = _snapshot(result)

    def finish(returns: ValueType | None) -> _Compiled:
        # Uses inside the callback are shared, uses of its result are independent.
        for arg, kind in zip(args, initial):
            arg.kind = kind
        result_type = observed.complete(returns) if returns is not None else observed
        if result_type.needs_annotation() and sig.return_annotation is not inspect.Signature.empty:
            try:
                declared = _declared_type(sig.return_annotation, fn, f"{name}.return")
            except _UnresolvedAnnotation as exc:
                if not isinstance(result, Expr) or _needs_binding(result):
                    raise
                result_type = dataclasses.replace(result_type, unresolved=str(exc))
            else:
                result_type = result_type.complete(declared)
        resolved = _resolve_value(frozen, result_type)
        ast = ESTreeFunctionExpression(
            id=None,
            params=params,
            body=ESTreeFunctionBody([ESTreeReturnStatement(resolved.ast)]),
        )
        return _Compiled(ast, result_type.complete(resolved.kind), tuple(arg.kind for arg in args))

    return _Prepared(observed, finish)
