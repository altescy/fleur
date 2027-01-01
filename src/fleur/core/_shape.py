"""Describe the JSON shape of a Fleur value type, for the runtime to validate decoded data."""

import types
from collections.abc import Mapping, Sequence
from typing import Any, ForwardRef, Literal, Union, get_args, get_origin

from fleur.types import JsonValue

from ._refs import ValueType
from .model import Model

Shape = dict[str, JsonValue]
_Definitions = dict[ValueType, tuple[str, JsonValue]]


def shape_of(value_type: object) -> Shape:
    """Return `{"root": shape, "defs": {...}}`, with each model described once under `defs`."""
    defs: _Definitions = {}
    root = _shape(ValueType.of(value_type), defs)
    return {"root": root, "defs": dict(defs.values())}


def _shape(kind: ValueType, defs: _Definitions) -> JsonValue:
    value_type, args = kind.origin, kind.args
    if isinstance(value_type, (str, ForwardRef)):
        raise TypeError(
            f"Http.expectJson() requires a resolved type. Got {value_type!r}. "
            "Pass the type object or wrap a named alias in TypeForm without quotes."
        )
    if value_type is None or value_type is type(None):
        return {"kind": "null"}
    if value_type is Any:
        return {"kind": "any"}
    if value_type is bool:
        return {"kind": "boolean"}
    if value_type is int:
        return {"kind": "integer"}
    if value_type is float:
        return {"kind": "number"}
    if value_type is str:
        return {"kind": "string"}
    if isinstance(value_type, type) and issubclass(value_type, Model):
        return _model_shape(value_type, kind, defs)

    if get_origin(value_type) is Literal:
        return {"kind": "literal", "values": [_literal(value) for value in get_args(value_type)]}
    if value_type is Union or value_type is types.UnionType:
        return {"kind": "union", "options": [_shape(option, defs) for option in args]}
    if value_type is tuple and len(args) == 2 and args[1].origin is Ellipsis:
        return {"kind": "list", "item": _shape(args[0], defs)}
    if isinstance(value_type, type) and issubclass(value_type, Mapping) and len(args) == 2:
        return {"kind": "dict", "value": _shape(args[1], defs)}
    if isinstance(value_type, type) and issubclass(value_type, Sequence) and value_type is not tuple and len(args) == 1:
        return {"kind": "list", "item": _shape(args[0], defs)}
    raise TypeError(f"Cannot describe the JSON shape of {value_type!r}")


def _literal(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError(f"Literal value {value!r} is not JSON")


def _model_shape(model: type[Model], kind: ValueType, defs: _Definitions) -> JsonValue:
    if kind in defs:
        return {"kind": "ref", "name": defs[kind][0]}
    name = f"{model.__module__}.{model.__qualname__}"
    if kind.args:
        name += f"[{len(defs)}]"
    # Reserve each specialization before following fields that can refer back to it.
    defs[kind] = (name, None)
    fields: dict[str, JsonValue] = {}
    for field in model.__state_fields__:
        fields[field] = _shape(kind.field(model, field), defs)
    defs[kind] = (name, {"kind": "object", "fields": fields})
    return {"kind": "ref", "name": name}
