import pytest
from typing_extensions import TypeAliasType, TypeForm

from fleur import Cmd, Cond, Expr, Model, Msg, MsgGroup, State, Url, builtins, emit
from fleur.core.model import model_ref
from fleur.js.builder import ident
from fleur.types import JsonValue


class HttpMsg(MsgGroup):
    OK: Msg[builtins.HttpResponse[str] | builtins.HttpResponse[JsonValue]] = Msg()
    ERR = Msg[builtins.HttpError]()


class TestHttp:
    def test_http_get_expect_json_compiles_to_runtime_http_request(self) -> None:
        cmd = Cmd.task(
            builtins.Http.get("https://example.com/todo", expect=builtins.Http.expectJson()),
            HttpMsg.OK,
            HttpMsg.ERR,
        )

        source = emit(cmd.__compile__())

        assert "__fleur.Cmd.task" in source
        assert "__fleur.Http.request" in source
        assert 'method: "GET"' in source
        assert 'url: "https://example.com/todo"' in source
        assert 'expect: "json"' in source

    def test_http_request_with_options_compiles_all_fields(self) -> None:
        cmd = Cmd.task(
            builtins.Http.request(
                "POST",
                "https://example.com/todo",
                expect=builtins.Http.expectText(),
                headers={"X-Trace": "trace-1"},
                body={"title": "Buy milk"},
                timeout_ms=3000,
                credentials="include",
            ),
            HttpMsg.OK,
            HttpMsg.ERR,
        )

        source = emit(cmd.__compile__())

        assert "__fleur.Http.request" in source
        assert 'method: "POST"' in source
        assert 'expect: "text"' in source
        assert 'headers: {"X-Trace": "trace-1"}' in source
        assert 'body: {title: "Buy milk"}' in source
        assert "timeoutMs: 3000" in source
        assert 'credentials: "include"' in source

    def test_http_post_compiles_to_runtime_http_request_with_body(self) -> None:
        cmd = Cmd.task(
            builtins.Http.post(
                "https://example.com/todo",
                expect=builtins.Http.expectText(),
                body={"title": "Buy milk"},
            ),
            HttpMsg.OK,
            HttpMsg.ERR,
        )

        source = emit(cmd.__compile__())

        assert "__fleur.Http.request" in source
        assert 'method: "POST"' in source
        assert 'body: {title: "Buy milk"}' in source

    def test_http_other_method_helpers_compile_to_runtime_http_request(self) -> None:
        cases = [
            (
                "PUT",
                builtins.Http.put("https://example.com/todo", expect=builtins.Http.expectJson(), body={"done": True}),
            ),
            (
                "PATCH",
                builtins.Http.patch("https://example.com/todo", expect=builtins.Http.expectJson(), body={"done": True}),
            ),
            ("DELETE", builtins.Http.delete("https://example.com/todo", expect=builtins.Http.expectJson())),
            ("HEAD", builtins.Http.head("https://example.com/todo", expect=builtins.Http.expectText())),
            ("OPTIONS", builtins.Http.options("https://example.com/todo", expect=builtins.Http.expectText())),
        ]

        for method, task in cases:
            cmd = Cmd.task(task, HttpMsg.OK, HttpMsg.ERR)
            source = emit(cmd.__compile__())
            assert "__fleur.Http.request" in source
            assert f'method: "{method}"' in source


class Screen(Model):
    todo_id: State[int]
    search: State[str]
    token: State[str]
    draft: State[str]


screen = model_ref(Screen, ident("model"))


def test_request_reads_url_query_headers_and_body_from_the_model() -> None:
    task = builtins.Http.post(
        Url.path("/todos/{id}", id=screen.todo_id),
        expect=builtins.Http.expectJson(),
        query={"q": screen.search, "page": 2},
        headers={"Authorization": "Bearer " + screen.token},
        body={"title": screen.draft, "tags": ["a", screen.search], "done": False},
    )
    source = emit(task.__compile__())

    assert 'url: ("/todos/"+encodeURIComponent(String(model.todo_id)))' in source
    assert "query: {q: model.search,page: 2}" in source
    assert 'headers: {Authorization: ("Bearer "+model.token)}' in source
    assert 'body: {title: model.draft,tags: ["a",model.search],done: false}' in source


def test_static_request_omits_empty_query() -> None:
    source = emit(builtins.Http.get("/status.txt", expect=builtins.Http.expectText(), query={}).__compile__())
    assert "query" not in source


class Problem(Model):
    message: State[str]


Screens = TypeAliasType("Screens", list[Screen])
Failure = TypeAliasType("Failure", Problem)


def test_typed_aliases_use_the_same_response_and_error_schemas() -> None:
    aliased = builtins.Http.expectJson(TypeForm(Screens), error=TypeForm(Failure))
    assert aliased == builtins.Http.expectJson(list[Screen], error=Problem)
    assert aliased.shape is not None
    assert aliased.error_shape is not None


def test_http_requires_runtime_types_for_string_type_forms() -> None:
    with pytest.raises(TypeError, match="resolved type.*Screen"):
        builtins.Http.expectJson(TypeForm("Screen"))
    with pytest.raises(TypeError, match="resolved type.*Problem"):
        builtins.Http.expectJson(Screen, error=TypeForm("list[Problem]"))


def test_typed_error_body_adds_its_shape_to_the_request() -> None:
    typed = emit(builtins.Http.get("/todos", expect=builtins.Http.expectJson(Screen, error=Problem)).__compile__())
    untyped = emit(builtins.Http.get("/todos", expect=builtins.Http.expectJson(Screen)).__compile__())

    assert 'errorShape: {root: {kind: "ref"' in typed and ".Problem" in typed
    assert "errorShape" not in untyped


def test_error_type_needs_a_body_type() -> None:
    with pytest.raises(TypeError, match="needs the type of the successful body"):
        builtins.Http.expectJson(error=Problem)  # pyright: ignore[reportCallIssue]


def test_explicit_null_type_is_distinct_from_omitting_a_schema() -> None:
    assert builtins.Http.expectJson().shape is None
    assert builtins.Http.expectJson(TypeForm(None)).shape == {"root": {"kind": "null"}, "defs": {}}
    assert builtins.Http.expectJson(Screen, error=TypeForm(None)).error_shape == {"root": {"kind": "null"}, "defs": {}}


class Entry(Model):
    n: State[int]

    @property
    def twice(self) -> Expr[int]:
        return self.n + self.n


class Responses(MsgGroup):
    ONE: Msg[builtins.HttpResponse["Entry"]] = Msg()
    MANY: Msg[builtins.HttpResponse[list[Entry]]] = Msg()
    FAILED: Msg[builtins.HttpError[Entry]] = Msg()


def test_http_body_references_bind_declared_models() -> None:
    update = Responses.cases(
        Responses.ONE.then(lambda event: State.set(Entry.n, event.body.twice)),
        Responses.MANY.then(lambda event: State.set(Entry.n, event.body[0].twice)),
        Responses.FAILED.then(
            lambda event: State.set(Entry.n, Cond.maybe(event.body, lambda item: item.twice, otherwise=0))
        ),
    )
    source = emit(update.__compile__())
    assert source.count(".event.body.n") == 2
    assert source.count(".event.body[0].n") == 2
    assert ".twice" not in source


def test_direct_construction_preserves_body_type_arguments() -> None:
    response = builtins.HttpResponse[list[Entry]](True, 200, "OK", "/", {}, [Entry(n=2)])
    error = builtins.HttpError[Entry]("status", "failed", body=Entry(n=3))
    assert emit(response.body[0].twice.__compile__()).count(".n") == 2
    assert emit(Cond.maybe(error.body, lambda item: item.twice).__compile__()).count(".n") == 2
