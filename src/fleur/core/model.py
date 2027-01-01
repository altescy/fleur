from __future__ import annotations

import sys
from collections.abc import Mapping
from copy import copy
from typing import Any, Generic, Never, Type, TypeVar, cast, get_origin, overload

from typing_extensions import Format, dataclass_transform

from fleur.js.ast import ESTreeExpression
from fleur.js.builder import call, ident, json_expr, member, member_expr, object_expr

from ._refs import ValueType, _initial_type, annotation_origin, value_ref, value_type
from .expr import Expr, _needs_binding, _snapshot, ensure_expr
from .runtime import MODEL_IDENT
from .types import FleurValue, FleurValueT, FleurValueU, ModelT, ModelT_co

ModelU = TypeVar("ModelU", bound="Model")


def _model_annotations(namespace: dict[str, Any]) -> Mapping[str, object]:
    annotations = namespace.get("__annotations__")
    if annotations is not None:
        return annotations
    if sys.version_info >= (3, 14):
        from annotationlib import call_annotate_function, get_annotate_from_class_namespace

        annotate = get_annotate_from_class_namespace(namespace)
        if annotate is not None:
            return call_annotate_function(annotate, Format.FORWARDREF)
    return {}


@dataclass_transform(kw_only_default=True)
class ModelMeta(type):
    def __new__(mcls, name: str, bases: tuple[type, ...], namespace: dict[str, Any]) -> type:
        state_fields: list[str] = []

        for field_name, annotation in _model_annotations(namespace).items():
            if not bases or annotation_origin(annotation) is not State:
                continue

            state_fields.append(field_name)
            if not hasattr(namespace.get(field_name), "__set_name__"):
                namespace[field_name] = State()

        cls = super().__new__(mcls, name, bases, namespace)

        inherited_fields: list[str] = []
        for base in bases:
            inherited_fields.extend(getattr(base, "__state_fields__", ()))

        merged_fields = tuple(dict.fromkeys([*inherited_fields, *state_fields]))
        setattr(cls, "__state_fields__", merged_fields)
        return cls


class Model(metaclass=ModelMeta):
    __state_fields__: tuple[str, ...] = ()
    __model_ref__: ESTreeExpression | None = None
    __ref_type__: ValueType | None = None
    _bound_fields: Mapping[str, ValueType] = {}

    def __bool__(self) -> bool:
        if self.__model_ref__ is not None:
            raise TypeError("Cannot use a model reference as a Python boolean")
        return True

    def __format__(self, format_spec: str) -> str:
        if self.__model_ref__ is not None:
            raise TypeError("Cannot format a model reference. Join text with a field using +")
        return super().__format__(format_spec)

    def __init__(self, **kwargs: Any) -> None:
        unknown = sorted(set(kwargs) - set(self.__state_fields__))
        if unknown:
            names = ", ".join(unknown)
            raise TypeError(f"Unknown model fields: {names}")

        missing = [name for name in self.__state_fields__ if name not in kwargs]
        if missing:
            names = ", ".join(missing)
            raise TypeError(f"Missing model fields: {names}")

        for key, value in kwargs.items():
            setattr(self, key, value)

    def _for_field(self, kind: ValueType) -> Model:
        if self.__model_ref__ is not None or getattr(self, "__orig_class__", None) is not None:
            return self
        declared = kind.present()
        if not declared.args or (specialized := declared.specialize_child(_initial_type(self))) is None:
            return self
        typed = copy(self)
        typed.__ref_type__ = specialized
        # Children were bound for the old owner. Rebind lazily on first access,
        # even when the new owner supplies the same generic arguments.
        typed._bound_fields = {}
        return typed

    def _refresh_children(self) -> None:
        if not self._bound_fields:
            return
        owner = value_type(self)
        for name, previous in self._bound_fields.items():
            kind = owner.field(type(self), name)
            if kind != previous:
                child = cast(Model, vars(self)[name])
                child.__ref_type__ = kind.specialize_child(_initial_type(child))
                self._bound_fields = {**self._bound_fields, name: kind}
                child._refresh_children()

    def __compile__(self) -> ESTreeExpression:
        if self.__model_ref__ is not None:
            return self.__model_ref__
        return object_expr((name, ensure_expr(getattr(self, name))) for name in self.__state_fields__)


class State(Generic[FleurValueT]):
    """Declare a field of a model.

    Read through the class, `Board.count` is a `Field`: a reference saying which field, for
    `State.set` and `forward`. It is not a value; a view or an update reads values from the model
    it receives, as `model.count`.
    """

    def __init__(self) -> None:
        self._name: str | None = None

    def __set_name__(self, owner: type[Model], name: str) -> None:
        self._name = name

    @overload
    def __get__(self, instance: None, owner: Type[ModelT]) -> "Field[ModelT, FleurValueT]": ...

    @overload
    def __get__(self: "State[ModelU]", instance: ModelT, owner: Type[ModelT]) -> ModelU: ...

    @overload
    def __get__(self, instance: ModelT, owner: Type[ModelT]) -> Expr[FleurValueT]: ...

    def __get__(
        self, instance: ModelT | None, owner: Type[ModelT]
    ) -> "Field[ModelT, FleurValueT] | Expr[FleurValueT] | Model":
        if self._name is None:
            raise AttributeError("State descriptor is not initialized")
        if instance is None:
            return Field[ModelT, FleurValueT](owner, (self._name,))

        kind = value_type(instance).field(type(instance), self._name)
        if instance.__model_ref__ is not None:
            return self._read(kind, member_expr(instance.__model_ref__, self._name))

        values = cast(dict[str, Expr[FleurValueT] | FleurValue], instance.__dict__)
        try:
            initial = values[self._name]
        except KeyError as exc:
            raise AttributeError(f"State '{self._name}' is not initialized") from exc

        if kind.model_type is not None and isinstance(initial, kind.model_type):
            if self._name in instance._bound_fields:
                if instance._bound_fields[self._name] != kind:
                    instance._refresh_children()
                return initial
            typed = initial._for_field(kind)
            if typed is not initial:
                values[self._name] = typed
                instance._bound_fields = {**instance._bound_fields, self._name: kind}
            return typed
        return self._read(kind, ensure_expr(initial, expected=kind))

    def _read(self, kind: ValueType, expr: ESTreeExpression) -> Expr[FleurValueT] | Model:
        return cast("Expr[FleurValueT] | Model", value_ref(kind, expr))

    def __set__(self, instance: Model, value: FleurValueT | Expr[FleurValueT]) -> None:
        if self._name is None:
            raise AttributeError("State descriptor is not initialized")
        if instance.__model_ref__ is not None:
            raise TypeError("Cannot assign a model reference directly; use State.set(...)")
        values = cast(dict[str, Expr[FleurValue] | FleurValue], instance.__dict__)
        if self._name in instance._bound_fields:
            instance._bound_fields = {k: v for k, v in instance._bound_fields.items() if k != self._name}
        # Python attaches __orig_class__ after __init__. Snapshot containers and
        # defer binding to the declared field type until the descriptor is read.
        values[self._name] = (
            _snapshot(value)
            if isinstance(value, Model) or _needs_binding(value)
            else Expr._typed(ensure_expr(value), value_type(value))
        )
        instance._refresh_children()

    @staticmethod
    def unchanged() -> "ModelUpdate[Never]":
        """Keep the model as it is, for a message that needs no state change."""
        return ModelUpdate()

    @staticmethod
    def set(field: "Field[ModelT, FleurValueU]", value: FleurValueU | Expr[FleurValueU]) -> "ModelUpdate[ModelT]":
        """Set a field, or a field of a nested model such as `Board.todo[Todo.title]`."""
        if _needs_binding(value):
            kind = field._value_type()
            value = Expr._typed(ensure_expr(value, expected=kind), kind)
        return ModelUpdate((field.path, value))


class _UpdateTree:
    """Combine writes to the same object before emitting a single shallow copy."""

    def __init__(self) -> None:
        self.value: ESTreeExpression | None = None
        self.children: dict[str, _UpdateTree] = {}

    def set(self, path: tuple[str, ...], value: ESTreeExpression) -> None:
        node = self
        for name in path:
            node = node.children.setdefault(name, _UpdateTree())
        # A later replacement supersedes earlier writes below this path.
        node.value = value
        node.children.clear()

    def compile(self, base: ESTreeExpression) -> ESTreeExpression:
        if self.value is not None:
            base = self.value
        if not self.children:
            return base
        changes = object_expr((key, child.compile(member_expr(base, key))) for key, child in self.children.items())
        return call(member("Object", "assign"), json_expr({}), base, changes)


class ModelUpdate(Generic[ModelT_co]):
    def __init__(self, *updates: tuple[str | tuple[str, ...], FleurValue | Expr[FleurValue]]) -> None:
        self.updates = updates

    @overload
    def __and__(self: ModelUpdate[Never], other: ModelUpdate[ModelU]) -> ModelUpdate[ModelU]: ...
    @overload
    def __and__(self, other: ModelUpdate[ModelT_co]) -> ModelUpdate[ModelT_co]: ...
    def __and__(self, other: ModelUpdate[Model]) -> ModelUpdate[Model]:
        return ModelUpdate(*self.updates, *other.updates)

    def __compile__(self) -> ESTreeExpression:
        tree = _UpdateTree()
        for path, value in self.updates:
            tree.set((path,) if isinstance(path, str) else path, ensure_expr(value))
        return tree.compile(ident(MODEL_IDENT))


class Field(Generic[ModelT_co, FleurValueT]):
    """A reference to a field of a model, such as `Board.count`, naming what to set or forward.

    It is not an expression, so it cannot be read as a value. Invariant in the value type, as a
    write target: a field of `int` does not accept the `str` that a wider type would allow.
    """

    def __init__(self, model_type: type[ModelT_co], path: tuple[str, ...]) -> None:
        self._model_type = model_type
        self._path = path

    @property
    def path(self) -> tuple[str, ...]:
        """The field names from the model to the referenced field."""
        return self._path

    def _value_type(self) -> ValueType:
        kind = ValueType.of(self._model_type)
        for name in self._path:
            model = kind.model_type
            if model is None:
                raise TypeError(f"Cannot resolve the field type of {self!r}")
            kind = kind.field(model, name)
        return kind

    def __getitem__(
        self: "Field[ModelT_co, ModelU]", key: "Field[ModelU, FleurValueU]"
    ) -> "Field[ModelT_co, FleurValueU]":
        """Refer to a field of the nested model held here, as in `Board.todo[Todo.title]`."""
        return Field(self._model_type, self._path + key.path)

    def __repr__(self) -> str:
        return f"Field({self._model_type.__name__}.{'.'.join(self._path)})"

    def __bool__(self) -> bool:
        raise TypeError(f"{self!r} is a field, use Cond.when(model.{'.'.join(self.path)}, ...) to test its value")

    def __format__(self, format_spec: str) -> str:
        raise TypeError(f"{self!r} is a field, join text with model.{'.'.join(self.path)} using +")


def top_level_name(field: Field[Any, Any]) -> str:
    """The name of a field of the model itself, where a forwarded child's model is stored."""
    if len(field.path) != 1:
        raise ValueError(f"forward() takes a field of the model itself, not the nested {field!r}")
    return field.path[0]


def model_ref(model_type: type[ModelT], expr: ESTreeExpression) -> ModelT:
    """Bind a model to an expression without constructing initial state."""
    return _model_ref(model_type, expr, ValueType.of(model_type))


def _model_ref(model_type: type[ModelT], expr: ESTreeExpression, kind: ValueType) -> ModelT:
    ref = object.__new__(get_origin(model_type) or model_type)
    ref.__model_ref__ = expr
    ref.__ref_type__ = kind
    return ref
