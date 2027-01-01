import json
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Generic, TypeVar

import pytest

from fleur import Array, Cond, Expr, Model, Msg, MsgGroup, Object, State, emit
from fleur.core import array, record
from fleur.core.function import Function, function

if TYPE_CHECKING:
    Result = Expr[int]
    Items = Expr[list["Item"]]


class Later(MsgGroup):
    APPLY: Msg[None, Function[["Item"], int]] = Msg()


class Item(Model):
    n: State[int]

    @property
    def twice(self) -> Expr[int]:
        return self.n + self.n


class Sale(Item):
    tax: State[int]

    @property
    def twice(self) -> Expr[int]:
        return self.tax + self.n


class Actions(MsgGroup):
    APPLY: Msg[None, Function[[int], int]] = Msg()


class Transforms(MsgGroup):
    READ: Msg[None, Function[[Item], int]] = Msg()
    ADD: Msg[None, Function[[int, Item], int]] = Msg()


class Slots(Model):
    read: State[Function[[Item], int]]


class Screen(Model):
    slots: State[Slots]


class Callbacks(Model):
    by_name: State[dict[str, list[Function[[Item], int]]]]


class HigherOrder(Model):
    apply: State[Function[[Function[[Item], int], Item], int]]
    factory: State[Function[[], Function[[Item], int]]]


class OptionalFactory(Model):
    factory: State[Function[[], Function[[Item], int] | None]]


T = TypeVar("T", bound=Model)


class Box(Model, Generic[T]):
    data: State[list[T]]
    read: State[Function[[T], int]]


class Panel(Model):
    box: State[Box[Item]]
    optional: State[Box[Item] | None]


def test_whole_model_writes_and_optional_children_use_the_destination_type() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    box: Box[Item] = Box(data=[], read=read)
    panel = Panel(box=box, optional=box)
    assert emit(panel.__compile__()).count(".n") == 4
    assert emit(State.set(Panel.box, box).__compile__()).count(".n") == 2
    assert emit(State.set(Panel.optional, box).__compile__()).count(".n") == 2
    assert emit(State.set(Panel.optional, None).__compile__()).endswith("{optional: null})")


def _evaluate(*values: Expr[int]) -> list[int | None]:
    runner = shutil.which("node") or shutil.which("bun")
    if runner is None:
        pytest.skip("JavaScript execution requires Node or Bun")
    expressions = ", ".join(emit(value.__compile__()) for value in values)
    result = subprocess.run(
        [runner, "-e", f"console.log(JSON.stringify([{expressions}]))"], text=True, capture_output=True, check=True
    )
    return json.loads(result.stdout)


def test_higher_order_signatures_reach_arguments_and_return_values() -> None:
    def apply(read: Function[[Item], int], item: Item) -> Expr[int]:
        return read(item)

    def add(x: int, k: int = 2) -> int:
        return x + k

    def invoke(fn: Function[[int, int], int]) -> Expr[int]:
        return fn(3, 5)

    def factory() -> Function[[Item], int]:
        return function(lambda item: item.twice)

    read: Function[[Item], int] = function(lambda item: item.twice)
    board = HigherOrder(apply=function(apply), factory=function(lambda: read))
    item = Item(n=3)
    assert _evaluate(
        function(apply)(read, item),
        board.apply(read, item),
        function(invoke)(function(add)),
        function(factory)()(item),
        board.factory()(item),
    ) == [6, 6, 8, 6, 6]


def test_optional_callback_return_uses_the_present_signature() -> None:
    def factory() -> Function[[Item], int] | None:
        return function(lambda item: item.twice)

    read: Function[[Item], int] = function(lambda item: item.twice)
    present = OptionalFactory(factory=function(lambda: read))
    absent = OptionalFactory(factory=function(lambda: None))
    item = Item(n=3)
    assert _evaluate(
        Cond.maybe(function(factory)(), lambda f: f(item), otherwise=0),
        Cond.maybe(present.factory(), lambda f: f(item), otherwise=0),
        Cond.maybe(absent.factory(), lambda f: f(item), otherwise=0),
    ) == [6, 6, 0]


class Registry(Model):
    readers: State[Sequence[Function[[Item], int]]]
    named: State[Mapping[str, Function[[Item], int]]]


def test_dsl_collections_defer_callbacks_until_their_destination_is_known() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    readers = array([read])
    named = record({"read": read})
    registry = Registry(readers=readers, named=named)
    item = Item(n=3)
    assert _evaluate(registry.readers[0](item), registry.named["read"](item)) == [6, 6]
    update = State.set(Registry.readers, readers) & State.set(Registry.named, named)
    assert emit(update.__compile__()).count(".n") == 4


def test_intermediate_expressions_keep_the_call_or_destination_signature() -> None:
    def add(x: int, k: int = 2) -> int:
        return x + k

    read: Function[[Item], int] = function(lambda item: item.twice)
    plus: Function[[int, int], int] = function(add)
    item = Item(n=3)
    readers = array([read])
    named = record({"n": read})
    selected = Cond.when(True, readers, readers)
    registry = Registry(readers=Array.concat(selected, []), named=Object.assign(named, {}))
    assert _evaluate(
        readers[0](item),
        named["n"](item),
        registry.readers[0](item),
        registry.named["n"](item),
        Cond.when(True, read, read)(item),
        Slots(read=Cond.when(True, read, read)).read(item),
        Array.concat(readers, [read])[1](item),
        Object.values(named)[0](item),
        array([plus])[0](3, 5),
    ) == [6] * 8 + [8]
    assert ".twice" not in emit(State.set(Registry.readers, selected).__compile__())


def test_callback_argument_use_supplies_the_deferred_source_signature() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    readers = array([read])
    named = record({"n": read})
    item = Item(n=3)
    assert _evaluate(
        Array.map(readers, lambda fn: fn(item))[0],
        Array.filter(readers, lambda fn: fn(item) > 0)[0](item),
        Cond.maybe(Array.get(readers, 0), lambda fn: fn(item), otherwise=0),
        Cond.maybe(Object.get(named, "n"), lambda fn: fn(item), otherwise=0),
    ) == [6, 6, 6, 6]


def test_all_callback_uses_contribute_to_one_signature() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    fs = array([read])
    item = Item(n=3)
    sale = Sale(n=1, tax=9)
    assert _evaluate(
        Array.map(fs, lambda f: f(sale) + f(item))[0],
        Array.map(fs, lambda f: f(item) + f(sale))[0],
        Cond.maybe(Array.get(fs, 0), lambda f: f(sale) + f(item), otherwise=0),
        Array.filter(fs, lambda f: f(sale) > 0)[0](item),
    ) == [8, 8, 8, 6]

    def add(x: int, k: int = 2) -> int:
        return x + k

    functions = array([function(add)])
    assert _evaluate(
        Array.map(functions, lambda f: f(3) + f(3, 5))[0],
        Array.map(functions, lambda f: f(3, 5) + f(3))[0],
    ) == [13, 13]


def test_deferred_calls_keep_resolved_parameter_and_result_types() -> None:
    item = Item(n=3)
    read: Function[[Item], int] = function(lambda x: x.twice)

    def run(cb: Function[[Item], int]) -> Expr[int]:
        return cb(item)

    def make(n: int) -> list[Item]:
        return [Item(n=n)]

    apply, create = function(run), function(make)
    assert _evaluate(
        array([apply])[0](read),
        Cond.when(True, apply, apply)(read),
        array([create])[0](3)[0].twice,
        Cond.when(True, create, create)(3)[0].twice,
    ) == [6, 6, 6, 6]


def test_tuple_branches_bind_only_the_requested_function_position() -> None:
    def inc(n: int) -> int:
        return n + 1

    read: Function[[Item], int] = function(lambda item: item.twice)
    plus = function(inc)
    item = Item(n=3)
    for flag in (True, False):
        pair = Cond.when(flag, (read, plus), (read, plus, 2))
        tail = Cond.when(flag, (plus, read), (plus, plus, read))
        assert _evaluate(pair[0](item), pair[1](3), tail[-1](item)) == [6, 4, 6]


def test_nested_callback_arguments_reach_their_source_collection() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    groups = array([[read]])
    named = array([{"read": read}])
    item = Item(n=3)
    sale = Sale(n=1, tax=9)
    assert _evaluate(
        Array.map(groups, lambda group: group[0](item))[0],
        Cond.maybe(Array.get(groups, 0), lambda group: group[0](item), otherwise=0),
        Array.map(named, lambda group: group["read"](sale) + group["read"](item))[0],
        groups[0][0](item),
    ) == [6, 6, 8, 6]


def test_returned_callbacks_and_entries_keep_their_source_types() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    readers = array([read])
    item = Item(n=3)
    calls = 0

    def keep(fn: Expr[Function[[Item], int]]) -> Expr[Function[[Item], int]]:
        nonlocal calls
        calls += 1
        return fn

    mapped = Array.map(readers, lambda fn: keep(fn))
    assert (
        _evaluate(
            Array.map(readers, lambda fn: fn)[0](item),
            mapped[0](item),
            mapped[0](item),
            Array.map(array([1]), lambda _: read)[0](item),
            Cond.maybe(Array.get(readers, 0), lambda fn: fn, otherwise=read)(item),
            Cond.maybe(Array.get(readers, 1), lambda fn: fn, otherwise=read)(item),
            Object.entries(record({"r": read}))[0][1](item),
            Object.entries(record({"i": item}))[0][1].twice,
        )
        == [6] * 8
    )
    sale = Sale(n=1, tax=9)
    maybe = Cond.maybe(Array.get(readers, 0), lambda fn: fn, otherwise=read)
    assert _evaluate(mapped[0](sale), maybe(item), maybe(sale), mapped[0](item)) == [10, 6, 10, 6]
    assert calls == 1


def test_deferred_collections_snapshot_nested_containers_at_assignment() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    readers = [read]
    named = {"read": read}
    nested = {"read": readers}
    raw = Registry(readers=readers, named=named)
    callbacks = Callbacks(by_name=nested)
    deferred = array(readers)
    by_name = record(named)
    readers.clear()
    named.clear()
    nested.clear()
    wrapped = Registry(readers=deferred, named=by_name)
    for registry in (raw, wrapped):
        assert emit(registry.__compile__()).count(".n") == 4
    assert emit(callbacks.__compile__()).count(".n") == 2


def test_function_state_uses_the_destination_signature() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    slots = Slots(read=read)
    callbacks = Callbacks(by_name={"read": [read]})
    for source in (
        emit(slots.read(Item(n=3)).__compile__()),
        emit(State.set(Slots.read, read).__compile__()),
        emit(State.set(Screen.slots[Slots.read], read).__compile__()),
        emit(callbacks.__compile__()),
        emit(State.set(Callbacks.by_name, {"read": [read]}).__compile__()),
    ):
        assert ".twice" not in source
        assert source.count(".n") == 2


def test_defaults_use_the_python_call_arity_including_array_callbacks() -> None:
    def add(x: Expr[int], k: int = 2) -> Expr[int]:
        return x + k

    def scale(x: int, factor: int = 2) -> int:
        return x * factor

    runner = shutil.which("node") or shutil.which("bun")
    if runner is None:
        pytest.skip("JavaScript execution requires Node or Bun")
    mapped = Array.map(array([3, 4, 5]), function(add))
    raw = Array.map(array([3, 4, 5]), add)
    scaled = function(scale)
    bound = Actions.APPLY.bind(function(scale))
    script = f"""
    const message = {emit(bound.__compile__())};
    console.log(JSON.stringify([
        {emit(mapped.__compile__())}, {emit(raw.__compile__())},
        {emit(scaled(3).__compile__())}, {emit(scaled(3, 5).__compile__())}, message().context(3),
    ]));
    """
    result = subprocess.run([runner, "-e", script], text=True, capture_output=True, check=True)
    assert json.loads(result.stdout) == [[5, 6, 7], [5, 6, 7], 6, 15, 6]


def double(n: int) -> int:
    return n + n


def read_twice(item: "Item") -> Expr[int]:
    return item.twice


def test_forward_reference_in_function_parameters_uses_the_declaring_scope() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    assert emit(Later.APPLY.bind(read).__compile__()).count(".n") == 2


def test_named_and_anonymous_function_contexts_execute_without_global_bindings() -> None:
    runner = shutil.which("node") or shutil.which("bun")
    if runner is None:
        pytest.skip("JavaScript execution requires Node or Bun")
    named = function(double)
    anonymous: Function[[int], int] = function(lambda n: n + n)
    update = Actions.cases(Actions.APPLY.then(lambda _, fn: State.set(Item.n, fn(3))))
    script = f"""
    const __fleur = {{Cmd: {{none() {{}}}}}};
    const update = {emit(update.__compile__())};
    const named = {emit(Actions.APPLY.bind(named).__compile__())};
    const anonymous = {emit(Actions.APPLY.bind(anonymous).__compile__())};
    console.log(JSON.stringify([
        update({{n: 0}}, named())[0].n,
        update({{n: 0}}, anonymous())[0].n,
        {emit(named(4).__compile__())},
    ]));
    """
    result = subprocess.run([runner, "-e", script], text=True, capture_output=True, check=True)
    assert json.loads(result.stdout) == [6, 6, 8]


def test_wrapped_callbacks_use_declared_or_supplied_model_type() -> None:
    items = array([Item(n=2)])
    wrapped = function(read_twice)
    anonymous: Function[[Item], int] = function(lambda item: item.twice)
    positive: Function[[Item], bool] = function(lambda item: item.twice > 0)
    assert emit(wrapped(Item(n=2)).__compile__()).count(".n") == 2
    assert emit(Array.map(items, wrapped).__compile__()) == emit(Array.map(items, read_twice).__compile__())
    for result in (Array.map(items, anonymous), Array.filter(items, positive), Array.sort_by(items, anonymous)):
        source = emit(result.__compile__())
        assert ".twice" not in source
        assert source.count(".n") == 2


def test_expression_results_do_not_require_type_checking_only_annotations() -> None:
    def calculate(item: Item) -> "Result":
        return item.twice - 1

    def count(item: Item) -> "Result":
        return Array.length(array([item]))

    def opaque(item: Item) -> "Result":
        return Expr(item.n.__compile__())

    items = array([Item(n=3)])
    assert _evaluate(Array.map(items, calculate)[0], function(count)(Item(n=3)), function(opaque)(Item(n=3))) == [
        5,
        1,
        3,
    ]


def test_unresolved_return_annotation_is_reported_at_structural_use() -> None:
    def make(n: int) -> "Items":
        return Expr(array([Item(n=n)]).__compile__())

    values = function(make)(3)
    assert "return [" in emit(values.__compile__())
    with pytest.raises(TypeError, match=r"make\.return.*Items"):
        _ = values[0].twice
    with pytest.raises(TypeError, match=r"make\.return.*Items"):
        _ = Array.map(values, lambda item: item.twice)


def test_known_argument_does_not_require_resolving_a_local_annotation() -> None:
    class Local(Item):
        pass

    def read(item: "Local") -> Expr[int]:
        return item.twice

    item = Local(n=1)
    assert emit(Array.map(array([item]), read).__compile__()).count(".n") == 2
    assert emit(function(read)(item).__compile__()).count(".n") == 2
    with pytest.raises(TypeError, match="Cannot resolve annotation for read.item"):
        _ = function(read).ast


def test_lambda_uses_each_model_parameter_in_direct_calls_and_message_contexts() -> None:
    read: Function[[Item], int] = function(lambda item: item.twice)
    add: Function[[int, Item], int] = function(lambda amount, item: amount + item.twice)
    for source in (
        emit(Transforms.READ.bind(read).__compile__()),
        emit(Transforms.ADD.bind(add).__compile__()),
        emit(read(Item(n=3)).__compile__()),
        emit(add(10, Item(n=3)).__compile__()),
    ):
        assert ".twice" not in source
        assert source.count(".n") == 2

    runner = shutil.which("node") or shutil.which("bun")
    if runner is None:
        pytest.skip("JavaScript execution requires Node or Bun")
    update = Transforms.cases(
        Transforms.READ.then(lambda _, fn: State.set(Item.n, fn(Item(n=4)))),
        Transforms.ADD.then(lambda _, fn: State.set(Item.n, fn(10, Item(n=4)))),
    )
    script = f"""
    const __fleur = {{Cmd: {{none() {{}}}}}};
    const update = {emit(update.__compile__())};
    const read = {emit(Transforms.READ.bind(read).__compile__())};
    const add = {emit(Transforms.ADD.bind(add).__compile__())};
    console.log(JSON.stringify([update({{}}, read())[0].n, update({{}}, add())[0].n]));
    """
    result = subprocess.run([runner, "-e", script], text=True, capture_output=True, check=True)
    assert json.loads(result.stdout) == [8, 18]
