from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Generic

from fleur.js.ast import (
    ESTreeArrayExpression,
    ESTreeExpression,
    ESTreeFunctionBody,
    ESTreeFunctionExpression,
    ESTreeGeneratedIdentifier,
    ESTreeReturnStatement,
)
from fleur.js.builder import function_expr, ident, object_expr, variable

from ._refs import value_type
from .cmd import Cmd
from .model import Model, _model_ref
from .runtime import COMPONENT_INIT, COMPONENT_SUBSCRIPTIONS, COMPONENT_UPDATE, COMPONENT_VIEW, MODEL_IDENT
from .sub import Sub
from .types import ModelT, MsgGroupT
from .update import Update
from .view import View


@dataclass(slots=True)
class _Init(Generic[ModelT, MsgGroupT]):
    model: ModelT
    cmd: Cmd[ModelT, MsgGroupT] = field(default_factory=Cmd.none)


class Component(Model, Generic[ModelT, MsgGroupT]):
    """A program part: a model to start from, and functions of the current model, as in Elm.

    `update`, `view` and `subscriptions` receive the model and read its values from it, as in
    `view=lambda model: Text(model.title)`. Fields named through the class, such as
    `Board.title`, are references for `State.set` and `forward`, not values.
    """

    def __init__(
        self,
        init: ModelT | tuple[ModelT, Cmd[ModelT, MsgGroupT]],
        update: Callable[[ModelT], Update[ModelT, MsgGroupT]],
        view: Callable[[ModelT], View[ModelT, MsgGroupT]],
        subscriptions: Callable[[ModelT], Sub[ModelT, MsgGroupT]] | None = None,
    ) -> None:
        """Start from a model, or from a model and a command to run first."""
        self.init: _Init[ModelT, MsgGroupT] = _Init(*init) if isinstance(init, tuple) else _Init(init)
        self.update: Callable[[ModelT], Update[ModelT, MsgGroupT]] = update
        self.view: Callable[[ModelT], View[ModelT, MsgGroupT]] = view
        self.subscriptions: Callable[[ModelT], Sub[ModelT, MsgGroupT]] | None = subscriptions

    @property
    def model_type(self) -> type[ModelT]:
        """The model type, taken from the initial model."""
        return type(self.init.model)

    def _model(self, binding: ESTreeGeneratedIdentifier) -> ModelT:
        return _model_ref(self.model_type, binding, value_type(self.init.model))

    def compile_update(self) -> ESTreeExpression:
        """The update as a JavaScript function of the model and the message."""
        model = ESTreeGeneratedIdentifier()
        return self.update(self._model(model))._compile(model)

    def compile_view(self) -> ESTreeFunctionExpression:
        """The view as a JavaScript function of this component's model."""
        model = ESTreeGeneratedIdentifier()
        body = self.view(self._model(model)).__compile__()
        # Internal forwarding reads the local parameter. User expressions capture
        # a unique binding even when embedded in another component's function.
        param = ident(MODEL_IDENT)
        return function_expr([param], variable(model, param), ESTreeReturnStatement(body))

    def __compile__(self) -> ESTreeExpression:
        init_model, init_cmd = self.init.model, self.init.cmd
        model = ESTreeGeneratedIdentifier()
        subscriptions = Sub.none() if self.subscriptions is None else self.subscriptions(self._model(model))

        init_fn = ESTreeFunctionExpression(
            id=None,
            params=[],
            body=ESTreeFunctionBody(
                body=[
                    ESTreeReturnStatement(
                        argument=ESTreeArrayExpression(
                            elements=[init_model.__compile__(), init_cmd.__compile__()],
                        ),
                    )
                ],
            ),
        )

        return object_expr(
            [
                (COMPONENT_INIT, init_fn),
                (COMPONENT_UPDATE, self.compile_update()),
                (COMPONENT_VIEW, self.compile_view()),
                (COMPONENT_SUBSCRIPTIONS, function_expr([model], ESTreeReturnStatement(subscriptions.__compile__()))),
            ]
        )
