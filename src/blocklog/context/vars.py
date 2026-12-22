from contextvars import ContextVar, Token

from blocklog.models.events import SessionContext

_context: ContextVar[tuple[SessionContext | None, object | None]] = ContextVar(
    "blocklog_context", default=(None, None)
)


def set_context(context: SessionContext | None, *, owner: object | None = None) -> Token:
    if owner is None:
        from blocklog._global import peek_global_client

        owner = context_owner() or peek_global_client()
    return _context.set((context, owner if context is not None else None))


def reset_context(token: Token) -> None:
    _context.reset(token)


def get_context(*, owner: object | None = None) -> SessionContext | None:
    context, current_owner = _context.get()
    return context if owner is None or owner is current_owner else None


def context_owner() -> object | None:
    return _context.get()[1]
