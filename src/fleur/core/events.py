from typing import Literal, Protocol

from .expr import Expr


class PointerEvent(Protocol):
    type: Expr[str]
    pointer_id: Expr[int]
    client_x: Expr[int | float]
    client_y: Expr[int | float]
    button: Expr[int]
    alt: Expr[bool]
    ctrl: Expr[bool]
    shift: Expr[bool]
    meta: Expr[bool]


class KeyboardEvent(Protocol):
    type: Expr[str]
    key: Expr[str]
    code: Expr[str]
    repeat: Expr[bool]
    alt: Expr[bool]
    ctrl: Expr[bool]
    shift: Expr[bool]
    meta: Expr[bool]


class InputEvent(Protocol):
    type: Expr[str]
    value: Expr[str]
    checked: Expr[bool]


class FocusEvent(Protocol):
    type: Expr[str]


class SubmitEvent(Protocol):
    type: Expr[str]


class DialogCloseEvent(Protocol):
    type: Expr[str]


class ToggleEvent(Protocol):
    type: Expr[str]
    open: Expr[bool]


class ToastCloseEvent(Protocol):
    type: Expr[str]
    reason: Expr[Literal["timeout", "dismiss"]]
