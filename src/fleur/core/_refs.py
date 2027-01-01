"""Runtime type information for symbolic DSL values, independent of their JS expressions."""

from __future__ import annotations

import sys
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Literal, TypeVar, Union, get_args, get_origin, get_type_hints

from typing_extensions import Format, TypeAliasType, get_annotations, get_original_bases

from fleur.js.ast import ESTreeExpression

if TYPE_CHECKING:
    from .expr import Expr
    from .model import Model
    from .types import FleurValue


_Owner = type | TypeAliasType | Callable[..., object]


class _UnresolvedAnnotation(TypeError):
    """A referenced annotation name is unavailable at runtime."""


def _resolve(annotation: object, owner: _Owner, name: str) -> object:
    # A single annotation in its defining namespace leaves unrelated
    # TYPE_CHECKING imports alone and still resolves nested forward references.
    def field() -> None: ...

    field.__annotations__ = {"return": annotation}
    scope = dict(vars(owner)) if isinstance(owner, type) else {}
    scope[owner.__name__] = owner
    scope.update({t.__name__: t for t in getattr(owner, "__type_params__", ())})
    module = sys.modules.get(owner.__module__ or "")
    try:
        return get_type_hints(field, vars(module) if module else {}, scope)["return"]
    except NameError as exc:
        raise _UnresolvedAnnotation(f"Cannot resolve annotation for {name}: {exc}") from exc


@cache
def field_annotation(owner: type, name: str) -> object:
    """Resolve only the requested field, including nested forward references."""
    for base in owner.__mro__:
        raw = get_annotations(base, format=Format.FORWARDREF)
        if name in raw:
            return _resolve(raw[name], base, f"{base.__qualname__}.{name}")
    return None


def annotation_origin(annotation: object) -> object:
    """Stop at the outer type so State can refer to a model still being defined."""
    return ValueType.of(annotation, outer_only=True).origin


def _alias_target(alias: TypeAliasType, outer_only: bool) -> object:
    if outer_only and sys.version_info >= (3, 14):
        from annotationlib import call_evaluate_function

        target = call_evaluate_function(alias.evaluate_value, Format.FORWARDREF)
    else:
        try:
            target = alias.__value__
        except NameError as exc:
            raise TypeError(f"Cannot resolve {alias.__name__}. Quote forward references in the alias: {exc}") from exc
    if outer_only and not isinstance(target, str):
        return target
    return _resolve(target, alias, alias.__name__)


@dataclass(frozen=True)
class ValueType:
    """Retain generic arguments without constructing new Python typing aliases."""

    origin: object = None
    args: tuple[ValueType, ...] = ()
    unresolved: str | None = None

    def require_resolved(self) -> None:
        if self.unresolved is not None:
            raise _UnresolvedAnnotation(self.unresolved)

    @classmethod
    def of(
        cls,
        annotation: object,
        bindings: Mapping[TypeVar, ValueType] | None = None,
        *,
        owner: _Owner | None = None,
        outer_only: bool = False,
    ) -> ValueType:
        return cls._expand(annotation, bindings or {}, (), owner, outer_only)

    @classmethod
    def _expand(
        cls,
        annotation: object,
        bindings: Mapping[TypeVar, ValueType],
        aliases: tuple[TypeAliasType, ...],
        owner: _Owner | None,
        outer_only: bool,
    ) -> ValueType:
        if annotation is None:
            return cls(type(None))
        if isinstance(annotation, TypeVar):
            return bindings.get(annotation, cls(annotation))
        origin = get_origin(annotation)
        base = origin if origin is not None else annotation
        if outer_only and not isinstance(base, TypeAliasType):
            return cls(base)
        if origin is Literal:
            # Literal's equality and hash include the value type (True != 1 here).
            return cls(annotation)
        if isinstance(annotation, tuple):
            # get_type_hints leaves forward references inside a ParamSpec tuple untouched.
            params = tuple(_resolve(p, owner, owner.__name__) if owner is not None else p for p in annotation)
            return cls(tuple, tuple(cls._expand(p, bindings, aliases, owner, False) for p in params))
        args = tuple(cls._expand(arg, bindings, aliases, owner, outer_only) for arg in get_args(annotation))
        if isinstance(base, TypeAliasType):
            if base in aliases:
                raise TypeError(f"Recursive type alias {base.__name__} cannot be expanded. Use a recursive Model.")
            substitutions = {p: arg for p, arg in zip(base.__type_params__, args) if isinstance(p, TypeVar)}
            target = _alias_target(base, outer_only)
            return cls._expand(target, {**bindings, **substitutions}, (*aliases, base), base, outer_only)
        return cls(base, args)

    @classmethod
    def merge(cls, *types_: ValueType) -> ValueType:
        """Combine evidence from alternative values, including empty collections."""
        known = [part for kind in types_ for part in kind.options() if part.origin is not None]
        if any(not isinstance(kind.origin, TypeVar) for kind in known):
            known = [kind for kind in known if not isinstance(kind.origin, TypeVar)]
        if not known:
            return next((kind for kind in types_ if kind.unresolved), cls())
        first = known[0]
        if all(kind == first for kind in known):
            return first
        present = [kind for kind in known if kind.origin is not type(None)]
        if len(present) != len(known):
            return cls(Union, (cls.merge(*present), cls(type(None))))
        if all(kind.origin is tuple for kind in known):
            if all(kind.fixed_tuple and len(kind.args) == len(first.args) for kind in known):
                columns = zip(*(kind.args for kind in known))
                return cls(tuple, tuple(cls.merge(*column) for column in columns))
            # Offsets from the end depend on each alternative's length.
            # Keep the alternatives until item() knows the requested index.
            return cls(Union, tuple(known))
        if all(kind._collection(Sequence) for kind in known):
            return cls.merge(*(kind.item() for kind in known)).sequence()
        if all(kind._collection(Mapping) for kind in known):
            return cls.merge(*(kind.item() for kind in known)).mapping()
        if first.model_type is not None and all(kind.model_type is not None for kind in known):
            from .model import Model

            for ancestor in first.model_type.__mro__:
                if ancestor is Model:
                    break
                if not issubclass(ancestor, Model):
                    continue
                bases = [kind._as_base(ancestor) for kind in known]
                if all(base is not None for base in bases):
                    columns = zip(*(base.args for base in bases if base is not None))
                    return cls(ancestor, tuple(cls.merge(*args) for args in columns))
        return cls(Union, tuple(known))

    def options(self) -> tuple[ValueType, ...]:
        if self.origin in (Union, types.UnionType):
            return tuple(part for arg in self.args for part in arg.options())
        return (self,)

    def for_read(self) -> ValueType:
        # Keep the declared alternatives intact for HTTP validation. Only a
        # symbolic read needs the common type of those alternatives.
        return self.merge(*self.args) if self.origin in (Union, types.UnionType) else self

    def _collection(self, base: type) -> bool:
        return isinstance(self.origin, type) and self.origin is not str and issubclass(self.origin, base)

    @property
    def model_type(self) -> type[Model] | None:
        from .model import Model

        if (
            isinstance(self.origin, type)
            and issubclass(self.origin, Model)
            and self.origin.__compile__ is Model.__compile__
        ):
            return self.origin
        return None

    def _bindings(self) -> dict[TypeVar, ValueType]:
        return dict(zip(getattr(self.origin, "__parameters__", ()), self.args))

    def function_parameters(self) -> tuple[ValueType, ...] | None:
        from .function import Function

        if self.origin is Function and self.args and self.args[0].origin is tuple:
            return self.args[0].args
        return None

    @classmethod
    def function(cls, params: tuple[ValueType, ...], result: ValueType) -> ValueType:
        from .function import Function

        return cls(Function, (cls(tuple, params), result))

    def needs_signature(self) -> bool:
        from .function import Function

        if self.origin is Function:
            return self.function_parameters() is None
        if self._collection(Sequence) or self._collection(Mapping) or self.origin in (Union, types.UnionType):
            return any(arg.needs_signature() for arg in self.args)
        return False

    def combine_uses(self, other: ValueType) -> ValueType:
        """Join independent calls, retaining every supplied argument position."""
        if self.fixed_tuple and other.fixed_tuple and len(self.args) == len(other.args):
            return ValueType(tuple, tuple(a.combine_uses(b) for a, b in zip(self.args, other.args)))
        if self._collection(Sequence) and other._collection(Sequence):
            return self.item().combine_uses(other.item()).sequence()
        if self._collection(Mapping) and other._collection(Mapping):
            return self.item().combine_uses(other.item()).mapping()
        left, right = self.function_parameters(), other.function_parameters()
        if left is None or right is None:
            return self.complete(other)
        params = tuple(
            self.merge(*(args[i] for args in (left, right) if i < len(args))) for i in range(max(len(left), len(right)))
        )
        return self.function(params, self.merge(self.args[-1], other.args[-1]))

    def needs_annotation(self) -> bool:
        """Only consult callback annotations for missing runtime type information."""
        from .expr import Expr
        from .function import Function

        if self.origin is None or isinstance(self.origin, TypeVar):
            return True
        if not self.args:
            return self.origin in (Function, Expr) or bool(getattr(self.origin, "__parameters__", ()))
        return any(arg.needs_annotation() for arg in self.args)

    def _as_base(self, target: type) -> ValueType | None:
        if self.origin is target:
            return self
        if not isinstance(self.origin, type) or not issubclass(self.origin, target):
            return None
        for base in get_original_bases(self.origin):
            parent = ValueType.of(base, self._bindings())
            if (result := parent._as_base(target)) is not None:
                return result
        return None

    def specialize_child(self, actual: ValueType) -> ValueType | None:
        """Solve a subclass's parameters from the declared type of the parent field."""
        base = self.model_type
        child = actual.model_type
        if base is None or child is None or not self.args:
            return None
        # A mutable field can later hold any value its declaration permits.
        # Use observations only for parameters the parent leaves open.
        if child is base:
            return self.complete(actual)
        template = ValueType(child)._as_base(base)
        if template is None:
            return None
        bindings: dict[TypeVar, ValueType] = {}
        _infer(template, self, bindings)
        if not bindings:
            return None
        inferred = ValueType(child, tuple(ValueType.of(t, bindings) for t in getattr(child, "__parameters__", ())))
        return inferred.complete(actual)

    def complete(self, declared: ValueType) -> ValueType:
        """Fill holes in an observed type without erasing more specific evidence."""
        if declared.origin is None or isinstance(declared.origin, TypeVar):
            return self
        if self.origin is None or isinstance(self.origin, TypeVar):
            return declared
        if declared.origin in (Union, types.UnionType) and self.origin not in (Union, types.UnionType, type(None)):
            present = [arg for arg in declared.options() if arg.origin is not type(None)]
            if len(present) == 1:
                return self.complete(present[0])
        if self.origin is declared.origin:
            if not self.args:
                return declared
            if len(self.args) == len(declared.args):
                return ValueType(self.origin, tuple(a.complete(b) for a, b in zip(self.args, declared.args)))
        if self.origin is not declared.origin and self.model_type is not None and declared.model_type is not None:
            return declared.specialize_child(self) or self
        if self._collection(Sequence) and declared._collection(Sequence):
            if declared.fixed_tuple:
                return declared
            return self.item().complete(declared.item()).sequence()
        if self._collection(Mapping) and declared._collection(Mapping):
            return self.item().complete(declared.item()).mapping()
        return self

    def member_type(self, defining: type, annotation: object) -> ValueType:
        """Apply the receiver's generic arguments in the descriptor's defining scope."""
        parent = self._as_base(defining)
        bindings = parent._bindings() if parent is not None else self._bindings()
        return ValueType.of(annotation, bindings, owner=defining)

    def field(self, owner: type[Model], name: str) -> ValueType:
        from .model import State

        defining = next(base for base in owner.__mro__ if name in vars(base))
        field = self.member_type(defining, field_annotation(defining, name))
        if field.origin is not State or not field.args:
            raise TypeError(f"{defining.__qualname__}.{name} must be declared as State[T]")
        return field.args[0]

    def present(self) -> ValueType:
        if self.origin in (Union, types.UnionType):
            values = [arg for arg in self.options() if arg.origin is not type(None)]
            if values:
                return self.merge(*values)
        return self

    @property
    def fixed_tuple(self) -> bool:
        return self.origin is tuple and bool(self.args) and self.args[-1].origin is not Ellipsis

    def item(self, index: int | None = None) -> ValueType:
        self.require_resolved()
        if self.origin in (Union, types.UnionType):
            return self.merge(*(option.item(index) for option in self.options()))
        if self.fixed_tuple:
            if index is not None and -len(self.args) <= index < len(self.args):
                return self.args[index]
            return self.merge(*self.args)
        if self.args and self._collection(Sequence):
            return self.args[0]
        if self.args and self._collection(Mapping):
            return self.args[-1]
        return ValueType()

    def with_item(self, item: ValueType, index: int | None = None) -> ValueType:
        """Propagate the requested element type to a deferred container."""
        if self.origin in (Union, types.UnionType):
            return ValueType(Union, tuple(option.with_item(item, index) for option in self.options()))
        if self.fixed_tuple and index is not None and -len(self.args) <= index < len(self.args):
            args = list(self.args)
            args[index] = item
            return ValueType(tuple, tuple(args))
        return item.mapping() if self._collection(Mapping) else item.sequence()

    def sequence(self) -> ValueType:
        return ValueType(Sequence, (self,))

    def mapping(self) -> ValueType:
        return ValueType(Mapping, (ValueType(str), self))


def _infer(template: ValueType, actual: ValueType, bindings: dict[TypeVar, ValueType]) -> None:
    """Match an initial value against a generic field, e.g. list[T] or T | None."""
    template = template.present()
    if actual.origin is None or actual.origin is type(None):
        return
    if template.model_type is not None and actual.origin is not template.origin:
        base = actual._as_base(template.model_type)
        if base is None:
            return
        actual = base
    if isinstance(template.origin, TypeVar):
        param = template.origin
        bindings[param] = ValueType.merge(bindings.get(param, ValueType()), actual)
    elif template.fixed_tuple:
        for index, expected in enumerate(template.args):
            _infer(expected, actual.item(index), bindings)
    elif template._collection(Sequence) or template._collection(Mapping):
        _infer(template.item(), actual.item(), bindings)
    elif template.origin is actual.origin:
        for expected, given in zip(template.args, actual.args):
            _infer(expected, given, bindings)


def _initial_type(value: Model) -> ValueType:
    from .model import Model

    declared = getattr(value, "__orig_class__", None)
    if declared is not None:
        return ValueType.of(declared)
    owner = type(value)
    parameters = getattr(owner, "__parameters__", ())
    if not parameters or not owner.__state_fields__:
        return ValueType(owner)
    bindings: dict[TypeVar, ValueType] = {}
    for name in owner.__state_fields__:
        template = ValueType(owner).field(owner, name)
        field = vars(value).get(name)
        # A parent's previous inference is not independent evidence about its child.
        observed = (
            _initial_type(field) if name in value._bound_fields and isinstance(field, Model) else value_type(field)
        )
        _infer(template, observed, bindings)
    return ValueType(owner, tuple(ValueType.of(t, bindings) for t in parameters))


def value_type(value: object) -> ValueType:
    from .expr import Expr
    from .model import Model

    if isinstance(value, Expr):
        return value._value_type
    if isinstance(value, Model):
        return value.__ref_type__ or _initial_type(value)
    if isinstance(value, Mapping):
        return ValueType.merge(*(value_type(item) for item in value.values())).mapping()
    if isinstance(value, tuple):
        return ValueType(tuple, tuple(value_type(item) for item in value))
    if isinstance(value, Sequence) and not isinstance(value, str):
        return ValueType.merge(*(value_type(item) for item in value)).sequence()
    return ValueType(type(value))


def value_ref(kind: ValueType, expr: ESTreeExpression) -> Expr[FleurValue] | Model:
    from .expr import Expr, ValueRef
    from .model import Model, _model_ref

    kind = kind.for_read()
    if isinstance(kind.origin, TypeVar):
        bound = kind.origin.__bound__
        if isinstance(bound, type) and issubclass(bound, Model):
            raise TypeError(
                f"Cannot infer model type {kind.origin.__name__}. Supply the generic type argument explicitly."
            )
    model = kind.model_type
    if model is not None:
        return _model_ref(model, expr, kind)
    if kind.origin is None:
        return ValueRef(expr)
    return Expr._typed(expr, kind)
