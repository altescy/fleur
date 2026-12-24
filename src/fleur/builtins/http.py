from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import EllipsisType
from typing import Generic, Literal, TypeAlias, Union, overload

from typing_extensions import TypeForm, TypeVar

from fleur.core._shape import Shape, shape_of
from fleur.core.expr import Expr
from fleur.core.model import Model, State
from fleur.core.runtime import RUNTIME_HTTP, RUNTIME_REQUEST, runtime_call
from fleur.core.task import TaskLike, TaskValueT
from fleur.core.types import FleurValue
from fleur.js.ast import ESTreeArrayExpression, ESTreeExpression
from fleur.js.builder import json_expr, object_expr
from fleur.types import JsonValue

HttpMethod = Literal["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"]
HttpErrorKind = Literal["network", "timeout", "abort", "decode", "status", "unknown"]
HttpCredentials = Literal["omit", "same-origin", "include"]
HttpQueryValue: TypeAlias = str | int | float | bool
HttpQuery: TypeAlias = Mapping[str, HttpQueryValue | Expr[HttpQueryValue]]
"""Query parameters, encoded and appended to the URL by the runtime."""
HttpHeaders: TypeAlias = Mapping[str, str | Expr[str]]
HttpBody: TypeAlias = Union[JsonValue, Expr[FleurValue], Mapping[str, "HttpBody"], Sequence["HttpBody"]]
"""A JSON body whose values, at any depth, may be read from the model."""


HttpErrorBodyT = TypeVar("HttpErrorBodyT", bound=FleurValue, default=JsonValue)
"""The type of an error response body: `JsonValue` unless `expectJson(..., error=...)` declares one."""
_ErrorT = TypeVar("_ErrorT", bound=FleurValue)


class HttpError(Model, Generic[HttpErrorBodyT]):
    """A failed request.

    For `kind="status"`, `body` holds the response body: checked against the `error` type given
    to `expectJson`, and `None` when it has another shape; without that type, the decoded JSON,
    or the text when the body is not JSON. Other kinds have no body.
    """

    kind: State[HttpErrorKind]
    message: State[str]
    url: State[str | None]
    status: State[int | None]
    status_text: State[str | None]
    body: State[HttpErrorBodyT | None]

    def __init__(
        self,
        kind: HttpErrorKind,
        message: str,
        url: str | None = None,
        status: int | None = None,
        status_text: str | None = None,
        body: HttpErrorBodyT | None = None,
    ) -> None:
        super().__init__(kind=kind, message=message, url=url, status=status, status_text=status_text, body=body)


class HttpResponse(Model, Generic[TaskValueT]):
    ok: State[bool]
    status: State[int]
    status_text: State[str]
    url: State[str]
    headers: State[dict[str, str]]
    body: State[TaskValueT]

    def __init__(
        self,
        ok: bool,
        status: int,
        status_text: str,
        url: str,
        headers: dict[str, str],
        body: TaskValueT,
    ) -> None:
        super().__init__(ok=ok, status=status, status_text=status_text, url=url, headers=headers, body=body)


@dataclass(frozen=True, slots=True)
class _HttpTask(TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]):
    expr: ESTreeExpression

    def __compile__(self) -> ESTreeExpression:
        return self.expr


@dataclass(frozen=True, slots=True)
class _Expect(Generic[TaskValueT, HttpErrorBodyT]):
    name: str = field(repr=False)
    shape: Shape | None = field(default=None, repr=False)
    error_shape: Shape | None = field(default=None, repr=False)


def _compile_body(value: HttpBody) -> ESTreeExpression:
    if isinstance(value, Expr):
        return value.__compile__()
    if isinstance(value, Mapping):
        return object_expr((key, _compile_body(item)) for key, item in value.items())
    if isinstance(value, Sequence) and not isinstance(value, str):
        return ESTreeArrayExpression([_compile_body(item) for item in value])
    return json_expr(value)


def _compile_strings(values: Mapping[str, HttpQueryValue | Expr[HttpQueryValue]]) -> ESTreeExpression:
    return object_expr(
        (key, value.__compile__() if isinstance(value, Expr) else json_expr(value)) for key, value in values.items()
    )


class Http:
    """Describe requests that the browser runs when a command schedules them.

    `url`, `query`, `headers` and `body` accept values read from the model. Build paths with
    parameters through `Url.path("/todos/{id}", id=...)`, which encodes each value.
    """

    @staticmethod
    @overload
    def expectJson() -> _Expect[JsonValue, JsonValue]: ...

    @staticmethod
    @overload
    def expectJson(body: TypeForm[TaskValueT]) -> _Expect[TaskValueT, JsonValue]: ...

    @staticmethod
    @overload
    def expectJson(body: TypeForm[TaskValueT], *, error: TypeForm[_ErrorT]) -> _Expect[TaskValueT, _ErrorT]: ...

    @staticmethod
    def expectJson(
        body: TypeForm[TaskValueT] | EllipsisType = ..., *, error: TypeForm[_ErrorT] | EllipsisType = ...
    ) -> _Expect[TaskValueT, _ErrorT] | _Expect[TaskValueT, JsonValue] | _Expect[JsonValue, JsonValue]:
        """Decode a JSON body, optionally checking it against a type such as `TodoOut` or `list[TodoOut]`.

        For a named alias such as `type Todos = list[TodoOut]`, use `TypeForm(Todos)`
        from `typing_extensions` so Pyright retains the aliased type. Pass runtime
        types or alias objects. String type expressions have no declaring scope here.

        With a type, the runtime validates the body like an Elm JSON decoder: a body of another
        shape fails with `HttpError(kind="decode")`, and a response whose status is not 2xx fails
        with `HttpError(kind="status")` instead of reaching the response handler. Its `body` is the
        error response, checked against `error` when given (for example FastAPI's validation
        error), so the handler takes `Msg[HttpError[ValidationError]]`. Without a type, the body is
        any `JsonValue` and every status reaches the response handler.
        """
        # None is itself a type form for JSON null. Omission means no schema.
        if body is ...:
            if error is not ...:
                raise TypeError("Http.expectJson(error=...) needs the type of the successful body as well")
            return _Expect[JsonValue, JsonValue]("json")
        if error is ...:
            return _Expect[TaskValueT, JsonValue]("json", shape_of(body))
        return _Expect[TaskValueT, _ErrorT]("json", shape_of(body), shape_of(error))

    @staticmethod
    def expectText() -> _Expect[str, JsonValue]:
        return _Expect("text")

    @staticmethod
    def request(
        method: HttpMethod,
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        body: HttpBody | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        fields: list[tuple[str, ESTreeExpression]] = [
            ("method", json_expr(method.upper())),
            ("url", url.__compile__() if isinstance(url, Expr) else json_expr(url)),
            ("expect", json_expr(expect.name)),
            *([("shape", json_expr(expect.shape))] if expect.shape is not None else []),
            *([("errorShape", json_expr(expect.error_shape))] if expect.error_shape is not None else []),
        ]
        if query:
            fields.append(("query", _compile_strings(query)))
        if headers is not None:
            fields.append(("headers", _compile_strings(headers)))
        if body is not None:
            fields.append(("body", _compile_body(body)))
        if timeout_ms is not None:
            fields.append(("timeoutMs", json_expr(timeout_ms)))
        if credentials is not None:
            fields.append(("credentials", json_expr(credentials)))
        return _HttpTask[TaskValueT, HttpErrorBodyT](runtime_call((RUNTIME_HTTP, RUNTIME_REQUEST), object_expr(fields)))

    @staticmethod
    def get(
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        return Http.request(
            "GET",
            url,
            expect=expect,
            query=query,
            headers=headers,
            timeout_ms=timeout_ms,
            credentials=credentials,
        )

    @staticmethod
    def post(
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        body: HttpBody | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        return Http.request(
            "POST",
            url,
            expect=expect,
            query=query,
            headers=headers,
            body=body,
            timeout_ms=timeout_ms,
            credentials=credentials,
        )

    @staticmethod
    def put(
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        body: HttpBody | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        return Http.request(
            "PUT",
            url,
            expect=expect,
            query=query,
            headers=headers,
            body=body,
            timeout_ms=timeout_ms,
            credentials=credentials,
        )

    @staticmethod
    def patch(
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        body: HttpBody | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        return Http.request(
            "PATCH",
            url,
            expect=expect,
            query=query,
            headers=headers,
            body=body,
            timeout_ms=timeout_ms,
            credentials=credentials,
        )

    @staticmethod
    def delete(
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        body: HttpBody | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        return Http.request(
            "DELETE",
            url,
            expect=expect,
            query=query,
            headers=headers,
            body=body,
            timeout_ms=timeout_ms,
            credentials=credentials,
        )

    @staticmethod
    def head(
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        return Http.request(
            "HEAD",
            url,
            expect=expect,
            query=query,
            headers=headers,
            timeout_ms=timeout_ms,
            credentials=credentials,
        )

    @staticmethod
    def options(
        url: str | Expr[str],
        *,
        expect: _Expect[TaskValueT, HttpErrorBodyT],
        query: HttpQuery | None = None,
        headers: HttpHeaders | None = None,
        timeout_ms: int | None = None,
        credentials: HttpCredentials | None = None,
    ) -> TaskLike[HttpResponse[TaskValueT], HttpError[HttpErrorBodyT]]:
        return Http.request(
            "OPTIONS",
            url,
            expect=expect,
            query=query,
            headers=headers,
            timeout_ms=timeout_ms,
            credentials=credentials,
        )
