from collections.abc import Mapping, Sequence
from typing import Any

from fleur.js.ast import ESTreeConditionalExpression, ESTreeMemberExpression
from fleur.js.builder import call, ident, literal, member_expr

from ._refs import ValueType, value_type
from .expr import Expr, _resolve_value, _Resolved, _snapshot, ensure_expr
from .types import FleurValueT, KeyT


class Object:
    @staticmethod
    def has(obj: Expr[Mapping[str, Any]], key: str | Expr[str]) -> Expr[bool]:
        return Expr(call(member_expr(obj.__compile__(), "hasOwnProperty"), ensure_expr(key)))

    @staticmethod
    def keys(obj: Expr[Mapping[KeyT, Any]]) -> Expr[Sequence[KeyT]]:
        return Expr(call(member_expr(ident("Object"), "keys"), obj.__compile__()))

    @staticmethod
    def values(obj: Expr[Mapping[str, FleurValueT]]) -> Expr[Sequence[FleurValueT]]:
        def build(expected: ValueType) -> _Resolved:
            source = _resolve_value(obj, expected.item().mapping())
            ast = call(member_expr(ident("Object"), "values"), source.ast)
            return _Resolved(ast, source.kind.item().sequence())

        return Expr._compose(obj._value_type.item().sequence(), build, obj)

    @staticmethod
    def entries(obj: Expr[Mapping[KeyT, FleurValueT]]) -> Expr[Sequence[tuple[KeyT, FleurValueT]]]:
        def entries_type(source: ValueType) -> ValueType:
            return ValueType(tuple, (ValueType(str), source.item())).sequence()

        def build(expected: ValueType) -> _Resolved:
            source = _resolve_value(obj, expected.item().item(1).mapping())
            ast = call(member_expr(ident("Object"), "entries"), source.ast)
            return _Resolved(ast, entries_type(source.kind))

        return Expr._compose(entries_type(obj._value_type), build, obj)

    @staticmethod
    def assign(
        target: Expr[Mapping[KeyT, FleurValueT]],
        *sources: Mapping[KeyT, FleurValueT] | Expr[Mapping[KeyT, FleurValueT]],
    ) -> Expr[Mapping[KeyT, FleurValueT]]:
        inputs = tuple(_snapshot(source) for source in sources)
        kind = ValueType.merge(target._value_type, *(value_type(source) for source in inputs))

        def build(expected: ValueType) -> _Resolved:
            first = _resolve_value(target, expected)
            expr = first.ast
            kinds = [first.kind]
            for source in inputs:
                resolved = _resolve_value(source, expected)
                expr = call(member_expr(ident("Object"), "assign"), expr, resolved.ast)
                kinds.append(resolved.kind)
            return _Resolved(expr, ValueType.merge(*kinds))

        return Expr._compose(kind, build, target, *inputs)

    @staticmethod
    def get(obj: Expr[Mapping[KeyT, FleurValueT]], key: KeyT | Expr[KeyT]) -> Expr[FleurValueT | None]:
        """Look up a key that may be missing, like Elm's `Dict.get`.

        `obj[key]` assumes that the key exists. This returns `None` for a missing key, including
        names inherited from the object prototype such as `"constructor"`.
        """

        def build(expected: ValueType) -> _Resolved:
            source = _resolve_value(obj, expected.present().mapping())
            compiled = source.ast
            name = ensure_expr(key)
            has_own = member_expr(member_expr(member_expr(ident("Object"), "prototype"), "hasOwnProperty"), "call")
            value = ESTreeMemberExpression(object=compiled, property=name, computed=True)
            ast = ESTreeConditionalExpression(
                test=call(has_own, compiled, name), consequent=value, alternate=literal(None)
            )

            return _Resolved(ast, source.kind.item())

        return Expr._compose(obj._value_type.item(), build, obj)
