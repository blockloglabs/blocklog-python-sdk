from contextlib import contextmanager

from blocklog.models.events import SessionContext

from .vars import reset_context, set_context


@contextmanager
def agent_session(*, agent_id=None, source="python-sdk", workflow_id=None, owner=None):
    context = SessionContext(agent_id=agent_id, source=source, workflow_id=workflow_id)
    token = set_context(context, owner=owner)
    try:
        yield context
    finally:
        reset_context(token)
