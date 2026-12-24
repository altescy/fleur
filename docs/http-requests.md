# Making HTTP requests

`Http.get` describes a request. Schedule it with `Cmd.task` in an update case to run it in
the browser. The command dispatches a message carrying either an `HttpResponse` or an `HttpError`.

## Load a text resource

Save this component as `status.py`. It disables the refresh button while a request is pending
and displays the response body after a successful request.

```python
from fleur import Cmd, Component, Cond, Http, HttpError, HttpResponse, Model, Msg, MsgGroup, State
from fleur.core import PointerEvent
from fleur.ui import Button, Text, VStack


class StatusModel(Model):
    pending: State[bool]
    text: State[str]


class StatusMsg(MsgGroup):
    REFRESH: Msg[PointerEvent] = Msg()
    RECEIVED: Msg[HttpResponse[str]] = Msg()
    FAILED: Msg[HttpError] = Msg()


def app() -> Component[StatusModel, StatusMsg]:
    return Component(
        StatusModel(pending=False, text="Refresh to check the service."),
        lambda _: StatusMsg.cases(
            StatusMsg.REFRESH.then(
                (
                    State.set(StatusModel.pending, True) & State.set(StatusModel.text, "Loading…"),
                    Cmd.task(
                        Http.get("/status.txt", expect=Http.expectText(), timeout_ms=4000),
                        ok=StatusMsg.RECEIVED,
                        err=StatusMsg.FAILED,
                    ),
                )
            ),
            StatusMsg.RECEIVED.then(
                lambda event: State.set(StatusModel.pending, False)
                & State.set(
                    StatusModel.text,
                    Cond.when(event.ok, event.body, "Could not load the service status."),
                )
            ),
            StatusMsg.FAILED.then(
                lambda event: State.set(StatusModel.pending, False) & State.set(StatusModel.text, event.message)
            ),
        ),
        lambda model: VStack(
            Button("Refresh", onclick=StatusMsg.REFRESH, props={"disabled": model.pending}),
            Text(model.text, props={"role": "status"}),
            gap="sm",
        ),
    )
```

Build the page, add its text resource and serve them from the same origin.

```bash
uv run fleur build status:app -o dist/index.html
echo "All systems operational" > dist/status.txt
uv run python -m http.server 8000 --directory dist
```

Open `http://127.0.0.1:8000` and click Refresh.

## Send values from the model

The URL, query, headers and body accept values read from the model. Build a path with
parameters through `Url.path`, which fills `{name}` placeholders (the same form as OpenAPI
paths) with percent-encoded values. A placeholder without a parameter, or a parameter without
a placeholder, raises `ValueError` when the update is built.

```python
from fleur import Http, Url

# Inside an update function, where `model` is the model it receives.
save = Http.put(
    Url.path("/todos/{id}", id=model.todo_id),
    expect=Http.expectJson(),
    query={"notify": True},
    headers={"Authorization": "Bearer " + model.token},
    body={"title": model.title, "done": False},
)
```

Schedule `save` with `Cmd.task` like any other request. The runtime appends `query` to the
URL with `URLSearchParams`, keeping an existing query string and fragment. A body that is not
a string is sent as JSON with `Content-Type: application/json` unless you set that header.
Values inside the body may come from the model at any depth.

## Decode typed JSON

Pass a type to `Http.expectJson` to receive the body as that type. Declare the response model
with `State` fields, like any other model.

```python
class Todo(Model):
    id: State[int]
    title: State[str]
    note: State[str | None]

load = Http.get("/todos", expect=Http.expectJson(list[Todo]))
# Declare LOADED as Msg[HttpResponse[list[Todo]]].
```

For an alias declared with `type` or `typing_extensions.TypeAliasType`, wrap the alias
in `TypeForm` at the call site. This lets Pyright infer the body type for both the
success and error handlers. Passing the alias object directly works at runtime but
Pyright sees only `TypeAliasType`. Pass the alias object without quotes.
`TypeForm("Todos")` leaves a string at runtime even if Pyright resolves its type.
`Http.expectJson` rejects these strings for both the success and error body because
they carry no namespace in which to resolve the names. Forward references inside
model declarations are resolved in the model's own module.

```python
from typing_extensions import TypeForm

type Todos = list[Todo]  # Python 3.12+
type Errors = dict[str, str]
load = Http.get("/todos", expect=Http.expectJson(TypeForm(Todos), error=TypeForm(Errors)))
# The handlers receive HttpResponse[list[Todo]] and HttpError[dict[str, str]].
```

Use `Http.expectJson()` to omit validation. `Http.expectJson(TypeForm(None))` checks
for a JSON `null` body.

The runtime checks the body against the type, like an Elm JSON decoder. A field of another
type or a missing required field fails with `HttpError(kind="decode")`, whose message locates
the mismatch, for example `body[0].title: expected string, got integer`. Extra fields are
ignored, and a missing field whose type allows `None` reads as `None`. A typed body describes a
successful response, so a status other than 2xx fails with `HttpError(kind="status")` instead
of reaching the response handler.

Inside a handler, `event.status` on a successful response is an `Expr[int]`, and `event.url`
is an `Expr[str]`. Use Fleur operations such as `String.trim(event.url)` for these browser
values. A text body is also an `Expr[str]`.

A decoded model body and the items of a model list are instances of their model, so read
their fields as attributes: `event.body.title` in a `then(lambda event: ...)` case, or
`Array.map(model.todos, lambda todo: Text(todo.title))` in a view. A misspelled field is a type error.

Supported types are `str`, `int`, `float`, `bool`, `None`, `Literal[...]`, unions, `list[T]`,
`Mapping[str, T]` and models. Another type raises `TypeError` when the request is built.

## Read error responses

A failed typed request carries the error response body in `HttpError.body`. Pass the shape of
the server's error to `expectJson` to read it with types, for example FastAPI's validation error:

```python
class Issue(Model):
    loc: State[list[str | int]]
    msg: State[str]


class ValidationError(Model):
    detail: State[list[Issue]]


create = Http.post("/todos", body={"title": model.title}, expect=Http.expectJson(Todo, error=ValidationError))
# Declare REJECTED as Msg[HttpError[ValidationError]] and pass it as the error message.
# Its case stores the detail list in a `State[list[Issue]]` field named `issues`.
Actions.REJECTED.then(
    lambda event: State.set(Editor.issues, Cond.maybe(event.body, then=lambda error: error.detail, otherwise=[]))
)
```

The runtime checks the error body against the type, like a successful body. An error response of
another shape, such as an HTML error page from a proxy, gives `body=None`. An empty body
is `None` too. In the example, `event.body` has type `Expr[ValidationError | None]` and
`Cond.maybe` gives the callback a `ValidationError`. Without `error`, the expression has type
`Expr[JsonValue | None]` and holds the decoded JSON or the response text. A timeout or a network failure while
the error body arrives is reported as that failure, not as a status error. The error message type must match: a request with
`error=ValidationError` takes `Msg[HttpError[ValidationError]]`, and the type checker rejects a
plain `Msg[HttpError]`.

## Handle responses and failures

- A request using `Http.expectText()` returns `HttpResponse[str]`. `Http.expectJson()` without a
  type returns `HttpResponse[JsonValue]` and does not check the body.
- Without a type, a decoded HTTP response arrives in the response handler even for a 404 or
  500. Use `response.ok`, `response.status`, or `response.status_text` to choose what to display.
- A network failure, timeout, abort, or decoding failure arrives in the error handler.
  Read `error.kind` for the category and `error.message` for details. The status fields
  are `None` when a response is unavailable.

Requests use the browser's fetch API and follow its CORS rules. Use relative URLs for resources
served alongside the app. A cross-origin endpoint must allow the page's origin.
