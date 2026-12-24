from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, ClassVar, Generic, TypeVar

import pytest
from typing_extensions import TypeAliasType

from fleur import Array, Component, Cond, Expr, Model, Msg, MsgGroup, Object, State, Sub, emit
from fleur.core import array, record
from fleur.core.function import function
from fleur.core.model import model_ref
from fleur.js.builder import ident
from fleur.ui import Text

if TYPE_CHECKING:
    from fleur.core import PointerEvent

T = TypeVar("T", bound=Model)


class Box(Model, Generic[T]):
    item: State[T]


class Catalog(Model):
    featured: State["Item"]
    box: State[Box["Item"]]
    items: State[Sequence["Item"]]
    lookup: State[Mapping[str, "Item"]]


class Item(Model):
    n: State[int]

    @property
    def twice(self) -> Expr[int]:
        return self.n + self.n


class ItemBox(Box[Item]):
    pass


def test_forward_and_generic_model_fields_resolve_after_class_creation() -> None:
    model = model_ref(Catalog, ident("model"))
    assert emit(model.featured.twice.__compile__()) == "(model.featured.n+model.featured.n)"
    assert emit(model.box.item.twice.__compile__()) == "(model.box.item.n+model.box.item.n)"
    assert emit(model_ref(ItemBox, ident("box")).item.twice.__compile__()) == "(box.item.n+box.item.n)"
    box = Box[Item](item=Item(n=2))
    assert emit(box.item.twice.__compile__()) == "(2+2)"


def test_collection_and_conditional_references_evaluate_computed_properties() -> None:
    model = model_ref(Catalog, ident("model"))
    items = Array.filter(model.items, lambda item: item.twice > 0)
    selected = Cond.when(True, items[0], model.lookup["one"])
    values = [
        selected.twice,
        Array.map(items, lambda item: item.twice),
        Array.map(items, lambda item: item)[0].twice,
        Object.values(model.lookup)[0].twice,
        Cond.maybe(Array.get(items, 0), lambda item: item.twice),
        Cond.maybe(Object.get(model.lookup, "one"), lambda item: item.twice),
        Expr[Sequence[Item]](ident("items"))[0].twice,
    ]
    for value in values:
        source = emit(value.__compile__())
        assert ".twice" not in source
        assert source.count(".n") >= 2


def test_symbolic_models_cannot_be_evaluated_by_python() -> None:
    model = model_ref(Catalog, ident("model"))
    with pytest.raises(TypeError, match="boolean"):
        bool(model.featured)
    with pytest.raises(TypeError, match="format"):
        _ = f"{model.items[0]}"


class Siblings(MsgGroup):
    CLICK: Msg["PointerEvent"] = Msg()
    TICK: Msg[int] = Msg()


class Marker(Model):
    @property
    def label(self) -> str:
        return "done"


class Rows(Model):
    other: ClassVar["PointerEvent"]
    marker: State[Marker]
    items: State[tuple[Item, ...]]


class Page(Model, Generic[T]):
    data: State[list[T]]
    some: State[T | None]


def test_only_the_requested_type_is_resolved() -> None:
    rows = Rows(marker=Marker(), items=(Item(n=1),))
    assert emit(rows.__compile__()) == "{marker: {},items: [{n: 1}]}"
    ref = model_ref(Rows, ident("rows"))
    assert ref.marker.label == "done"
    assert emit(ref.items[0].twice.__compile__()) == "(rows.items[0].n+rows.items[0].n)"
    assert Sub.interval("clock", 10, Siblings.TICK).keys == ("clock",)
    with pytest.raises(TypeError, match=r"Siblings\.CLICK.*PointerEvent"):
        Siblings.CLICK.then(lambda _: State.unchanged())


def test_generic_fields_bind_after_initialization_and_infer_from_values() -> None:
    page = Page[Item](data=[], some=None)
    assert emit(page.data[0].twice.__compile__()) == "([][0].n+[][0].n)"
    assert ".twice" not in emit(Cond.maybe(page.some, lambda item: item.twice).__compile__())
    unknown: Page[Item] = Page(data=[], some=None)
    with pytest.raises(TypeError, match="generic type argument"):
        _ = unknown.data[0].twice
    initial: Box[Item] = Box(item=Item(n=2))
    app = Component(
        initial,
        lambda _: Siblings.cases(Siblings.TICK.then(State.unchanged()), Siblings.CLICK.then(State.unchanged())),
        lambda m: Text("value=" + m.item.twice),
    )
    source = emit(app.compile_view())
    assert source.count(".item.n") == 2
    assert ".twice" not in source


def test_collections_merge_evidence_from_all_inputs() -> None:
    model = model_ref(Catalog, ident("model"))
    empty: Expr[Sequence[Item]] = array([])
    blank: Expr[Mapping[str, Item]] = record({})
    items: list[Item] = []
    choices: list[Expr[Sequence[Item]]] = [
        Cond.when(True, items, model.items),
        Cond.when(False, model.items, items),
        Cond.maybe(Array.get(model.items, 0), lambda _: empty, otherwise=model.items),
        Array.concat(empty, model.items),
    ]
    for choice in choices:
        source = emit(Array.map(choice, lambda item: item.twice).__compile__())
        assert ".twice" not in source
        assert source.count(".n") == 2
    assert emit(Object.assign(blank, model.lookup)["a"].twice.__compile__()).count(".n") == 2
    optional: Expr[Sequence[Item | None]] = array([None, Item(n=2)])
    assert emit(Cond.maybe(optional[1], lambda item: item.twice).__compile__()).count(".n") == 2


Items = TypeAliasType("Items", list[Item])
Millis = TypeAliasType("Millis", int)
Skip = TypeAliasType("Skip", None)
Values = TypeAliasType("Values", list[T], type_params=(T,))


class Aliases(Model):
    items: State[Items]
    values: State[Values[Item]]


class Events(MsgGroup):
    CLOCK: Msg[Millis] = Msg()
    IGNORE: Msg[Skip] = Msg()


def test_aliases_keep_their_underlying_model_and_event_types() -> None:
    model = model_ref(Aliases, ident("m"))
    assert emit(model.items[0].twice.__compile__()) == "(m.items[0].n+m.items[0].n)"
    assert emit(model.values[0].twice.__compile__()) == "(m.values[0].n+m.values[0].n)"
    assert "event: null" in emit(Events.IGNORE.__compile__())
    assert "event: event" in emit(Sub.interval("clock", 100, Events.CLOCK).__compile__())


class Leaf(Item):
    cost: State[int]


class Sale(Item):
    tax: State[int]

    @property
    def twice(self) -> Expr[int]:
        return self.tax + self.n


class Pair(Model):
    items: State[tuple[Sale, Item]]
    index: State[int]


def test_conditional_tuples_merge_positions_but_concat_merges_elements() -> None:
    left = model_ref(Pair, ident("pair")).items
    right = Expr[tuple[Sale, Sale]](ident("other"))
    choices = Cond.when(True, left, right)
    assert emit(choices[0].tax.__compile__()).endswith("[0].tax")
    assert ".tax" in emit(choices[0].twice.__compile__())
    assert ".at(-1).n" in emit(choices[-1].twice.__compile__())
    assert ".tax" not in emit(choices[-1].twice.__compile__())
    assert ".tax" not in emit(Array.concat(left, right)[0].twice.__compile__())


def test_unequal_tuples_keep_common_positions_from_either_end() -> None:
    short = Expr[tuple[Sale, Item, Sale]](ident("short"))
    long = Expr[tuple[Sale, Item, Item, Sale]](ident("long"))
    selected = Cond.when(True, short, long)
    assert "[0].tax" in emit(selected[0].twice.__compile__())
    assert ".at(-1).tax" in emit(selected[-1].tax.__compile__())
    assert ".tax" not in emit(selected[-2].twice.__compile__())
    index = Expr[int](ident("i"))
    assert ".at(i).n" in emit(selected[index].twice.__compile__())
    assert ".tax" not in emit(Array.map(selected, lambda item: item.twice).__compile__())


def test_fixed_tuple_uses_position_for_known_indices_and_common_type_for_iteration() -> None:
    pair = model_ref(Pair, ident("pair"))
    assert emit(pair.items[0].twice.__compile__()) == "(pair.items[0].tax+pair.items[0].n)"
    assert emit(pair.items[1].twice.__compile__()) == "(pair.items[1].n+pair.items[1].n)"
    assert emit(pair.items[-1].twice.__compile__()) == "(pair.items.at(-1).n+pair.items.at(-1).n)"
    assert (
        emit(pair.items[pair.index].twice.__compile__()) == "(pair.items.at(pair.index).n+pair.items.at(pair.index).n)"
    )
    assert ".tax" in emit(Cond.maybe(Array.get(pair.items, -2), lambda item: item.twice).__compile__())
    for value in (
        pair.items[pair.index].twice,
        Array.map(pair.items, lambda item: item.twice),
        Array.filter(pair.items, lambda item: item.n > 0)[0].twice,
        Array.sort_by(pair.items, lambda item: item.n)[0].twice,
    ):
        source = emit(value.__compile__())
        assert ".tax" not in source
        assert source.count(".n") >= 2


class Mixed(Model):
    rows: State[list[Item] | tuple[Item, ...]]
    selected: State[Leaf | Item | None]
    page: State[Page[Item]]


def test_union_items_and_subclasses_retain_common_properties() -> None:
    model = model_ref(Mixed, ident("m"))
    first, second = Item(n=2), Leaf(n=3, cost=1)
    items: list[Item] = [first, second]
    results = [
        Array.map(model.rows, lambda item: item.twice),
        model.rows[0].twice,
        Cond.maybe(model.selected, lambda item: item.twice),
        Cond.when(True, first, second).twice,
        Cond.when(True, second, first).twice,
        Array.map(array(items), lambda item: item.twice),
    ]
    for result in results:
        source = emit(result.__compile__())
        assert source.count(".n") == 2
        assert ".twice" not in source


U = TypeVar("U", bound=Model)


class Child(Box[U], Generic[U]):
    pass


def test_nested_generic_initial_values_keep_assignments_between_reads() -> None:
    shared: Page[Item] = Page(data=[], some=None)
    parent = Mixed(rows=[], selected=None, page=shared)
    child = parent.page
    child.data = [Item(n=7)]
    assert "data: [{n: 7}]" in emit(parent.__compile__())
    assert parent.page is child
    assert emit(shared.data.__compile__()) == "[]"
    replacement = Page[Item](data=[], some=None)
    parent.page = replacement
    parent.page.some = Item(n=3)
    assert parent.page is replacement
    assert "some: {n: 3}" in emit(parent.__compile__())


class ChildPage(Page[U], Generic[U]):
    pass


class Library(Model, Generic[T]):
    page: State[Page[T]]


class Shelf(Model):
    library: State[Library[Item]]


class InferredRows(Model, Generic[T]):
    page: State[Page[T]]
    others: State[list[T]]


def test_sibling_assignment_refreshes_inferred_child_without_losing_writes() -> None:
    others: list[Item] = [Sale(n=1, tax=9)]
    page: Page[Item] = Page(data=[], some=None)
    rows = InferredRows(page=page, others=others)
    child = rows.page
    assert ".tax" in emit(child.data[0].twice.__compile__())
    rows.others = [Item(n=4)]
    rows.page.data = [Item(n=4)]
    assert rows.page is child
    assert emit(child.data[0].twice.__compile__()) == "([{n: 4}][0].n+[{n: 4}][0].n)"
    assert emit(page.data.__compile__()) == "[]"


@pytest.mark.parametrize("prefetch", [False, True])
@pytest.mark.parametrize("data", [[], [Sale(n=1, tax=9)], [Item(n=2)]])
def test_parent_rebinds_previously_read_descendants(prefetch: bool, data: list[Item]) -> None:
    library = Library(page=Page(data=data, some=None))
    if prefetch:
        _ = library.page
    first = Shelf(library=library)
    second = Shelf(library=library)
    page = first.library.page
    page.data = [Item(n=4)]
    assert first.library.page is page
    assert emit(page.data[0].twice.__compile__()) == "([{n: 4}][0].n+[{n: 4}][0].n)"
    assert emit(second.library.page.data.__compile__()) == emit(array(data).__compile__())
    assert emit(library.page.data.__compile__()) == emit(array(data).__compile__())


class GenericPair(Model, Generic[T, U]):
    items: State[tuple[T, U]]


class ExtraPage(Page[T], Generic[T, U]):
    extra: State[U]


def test_declared_child_type_survives_replacement_of_inferred_subclass() -> None:
    data: list[Item] = [Sale(n=1, tax=9)]
    for page in (Page(data=data, some=None), ChildPage(data=data, some=None)):
        parent = Mixed(rows=[], selected=None, page=page)
        parent.page.data = [Item(n=4)]
        source = emit(parent.page.data[0].twice.__compile__())
        assert ".tax" not in source
        assert source.count(".n") == 2


def test_generic_tuple_keeps_evidence_for_each_position() -> None:
    items = (Sale(n=1, tax=9), Item(n=5))
    pair: GenericPair[Sale, Item] = GenericPair(items=items)
    assert ".tax" in emit(pair.items[0].twice.__compile__())
    assert ".tax" not in emit(pair.items[1].twice.__compile__())


def test_parent_supplies_only_missing_child_parameters() -> None:
    page: ExtraPage[Item, Sale] = ExtraPage(data=[], some=None, extra=Sale(n=1, tax=9))
    parent = Mixed(rows=[], selected=None, page=page)
    assert isinstance(parent.page, ExtraPage)
    assert emit(parent.page.extra.twice.__compile__()) == "(9+1)"
    assert emit(parent.page.data[0].twice.__compile__()).count(".n") == 2
    assert "extra: {n: 1,tax: 9}" in emit(parent.__compile__())


def test_direct_call_combines_argument_evidence_and_parameter_annotations() -> None:
    def read(pair: tuple[Sale, Item]) -> Expr[int]:
        return pair[0].twice

    def count(page: Page[Item]) -> Expr[int]:
        return Array.length(Array.map(page.data, lambda item: item.twice))

    assert ".tax" in emit(function(read)((Sale(n=1, tax=9), Item(n=5))).__compile__())
    assert emit(function(count)(Page(data=[], some=None)).__compile__()).count(".n") == 2


def test_nested_generic_subclasses_propagate_types_in_both_directions() -> None:
    parent = Mixed(rows=[], selected=None, page=ChildPage(data=[], some=None))
    assert isinstance(parent.page, ChildPage)
    assert emit(parent.page.data[0].twice.__compile__()).count(".n") == 2
    initial: Library[Item] = Library(page=ChildPage[Item](data=[], some=None))
    app = Component(
        initial,
        lambda _: Events.cases(Events.CLOCK.then(State.unchanged()), Events.IGNORE.then(State.unchanged())),
        lambda model: Text("value=" + model.page.data[0].twice),
    )
    assert emit(app.compile_view()).count(".page.data[0].n") == 2


def test_declared_and_inherited_generic_arguments_survive_initialization() -> None:
    page: Page[Item] = Page(data=[], some=None)
    catalog = Mixed(rows=[], selected=None, page=page)
    for parent in (catalog, model_ref(Mixed, ident("m"))):
        assert emit(Array.map(parent.page.data, lambda item: item.twice).__compile__()).count(".n") == 2
    # Reading a typed field must not specialize a shared initial value in place.
    with pytest.raises(TypeError, match="generic type argument"):
        _ = page.data[0].twice
    initial: Child[Item] = Child(item=Item(n=2))
    app = Component(
        initial,
        lambda _: Events.cases(Events.CLOCK.then(State.unchanged()), Events.IGNORE.then(State.unchanged())),
        lambda child: Text("value=" + child.item.twice),
    )
    assert emit(app.compile_view()).count(".item.n") == 2
