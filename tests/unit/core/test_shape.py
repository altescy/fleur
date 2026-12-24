import json
from collections.abc import Mapping
from typing import Generic, Literal, TypeVar

import pytest
from typing_extensions import TypeAliasType

from fleur import Model, State
from fleur.core._shape import shape_of


class Tag(Model):
    label: State[str]


class Todo(Model):
    id: State[int]
    title: State[str]
    done: State[bool]
    score: State[float]
    state: State[Literal["open", "done"]]
    note: State[str | None]
    tags: State[list[Tag]]
    counts: State[Mapping[str, int]]


class Node(Model):
    children: State[list["Node"]]


def test_model_shape_lists_each_field() -> None:
    schema = shape_of(list[Todo])
    todo, tag = f"{__name__}.Todo", f"{__name__}.Tag"

    assert schema["root"] == {"kind": "list", "item": {"kind": "ref", "name": todo}}
    assert schema["defs"] == {
        todo: {
            "kind": "object",
            "fields": {
                "id": {"kind": "integer"},
                "title": {"kind": "string"},
                "done": {"kind": "boolean"},
                "score": {"kind": "number"},
                "state": {"kind": "literal", "values": ["open", "done"]},
                "note": {"kind": "union", "options": [{"kind": "string"}, {"kind": "null"}]},
                "tags": {"kind": "list", "item": {"kind": "ref", "name": tag}},
                "counts": {"kind": "dict", "value": {"kind": "integer"}},
            },
        },
        tag: {"kind": "object", "fields": {"label": {"kind": "string"}}},
    }


def test_recursive_model_refers_to_itself() -> None:
    node = f"{__name__}.Node"
    assert shape_of(Node)["defs"] == {
        node: {"kind": "object", "fields": {"children": {"kind": "list", "item": {"kind": "ref", "name": node}}}}
    }


def test_unsupported_types_fail_when_the_request_is_built() -> None:
    with pytest.raises(TypeError, match="Cannot describe the JSON shape"):
        shape_of(set[int])


Tags = TypeAliasType("Tags", list[Tag])
Recursive = TypeAliasType("Recursive", list["Recursive"])


def test_aliases_expand_for_http_without_collapsing_union_alternatives() -> None:
    assert shape_of(Tags) == shape_of(list[Tag])
    assert shape_of(Tags | None) == shape_of(list[Tag] | None)
    with pytest.raises(TypeError, match="Recursive type alias"):
        shape_of(Recursive)


T = TypeVar("T", int, str)

Code = TypeVar("Code", bound=int)


class Result(Model, Generic[Code]):
    code: State[Code]


class Results(Model):
    number: State[Result[Literal[1]]]
    flag: State[Result[Literal[True]]]


def test_literal_specializations_distinguish_booleans_from_integers() -> None:
    schema = shape_of(Results)
    defs = schema["defs"]
    assert isinstance(defs, dict)
    assert len(defs) == 3
    # Python equality alone would accept 1 in place of True.
    encoded = json.dumps(defs)
    assert '"values": [1]' in encoded
    assert '"values": [true]' in encoded


TagField = TypeAliasType("TagField", State[Tag])
QuotedField = TypeAliasType("QuotedField", "State[str]")
FieldOf = TypeAliasType("FieldOf", State[Code], type_params=(Code,))
V = TypeVar("V")
Wrap = TypeAliasType("Wrap", V, type_params=(V,))
WrappedField = TypeAliasType("WrappedField", Wrap[State[Code]], type_params=(Code,))


class AliasedFields(Model):
    tag: TagField
    count: FieldOf[int]
    wrapped: WrappedField[int]
    quoted: QuotedField


Children = TypeAliasType("Children", State[list["Branch"]])


class Branch(Model):
    children: Children


def test_state_alias_preserves_recursive_model_references() -> None:
    branch = f"{__name__}.Branch"
    assert shape_of(Branch)["defs"] == {
        branch: {"kind": "object", "fields": {"children": {"kind": "list", "item": {"kind": "ref", "name": branch}}}}
    }


def test_state_aliases_register_fields_for_models_and_schemas() -> None:
    model = AliasedFields(tag=Tag(label="done"), count=1, wrapped=2, quoted="ok")
    assert model.__state_fields__ == ("tag", "count", "wrapped", "quoted")
    assert isinstance(model.tag, Tag)
    defs = shape_of(AliasedFields)["defs"]
    assert isinstance(defs, dict)
    assert defs[f"{__name__}.AliasedFields"] == {
        "kind": "object",
        "fields": {
            "tag": {"kind": "ref", "name": f"{__name__}.Tag"},
            "count": {"kind": "integer"},
            "wrapped": {"kind": "integer"},
            "quoted": {"kind": "string"},
        },
    }


class Tree(Model, Generic[T]):
    value: State[T]
    children: State[list["Tree[T]"]]


def test_recursive_generic_models_have_separate_definitions_for_each_argument() -> None:
    schema = shape_of(Tree[int] | Tree[str])
    defs = schema["defs"]
    assert isinstance(defs, dict)
    assert len(defs) == 2
    for (name, definition), kind in zip(defs.items(), ("integer", "string"), strict=True):
        assert definition == {
            "kind": "object",
            "fields": {
                "value": {"kind": kind},
                "children": {"kind": "list", "item": {"kind": "ref", "name": name}},
            },
        }
