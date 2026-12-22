from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from blocklog.client import BlocklogClient

_global_client: Optional["BlocklogClient"] = None


def peek_global_client() -> "BlocklogClient | None":
    return _global_client


def get_client() -> "BlocklogClient":
    from blocklog.context.vars import context_owner

    owner = context_owner()
    if owner is not None:
        from blocklog.client import BlocklogClient

        if not isinstance(owner, BlocklogClient):
            raise RuntimeError("Use the explicit async client within an async Blocklog session")
        return owner
    if _global_client is None:
        raise RuntimeError(
            "Blocklog API key not configured.\n\n"
            "Use:\n"
            "from blocklog import init\n"
            'init(api_key="YOUR_API_KEY")'
        )
    return _global_client


def set_client(client: "BlocklogClient") -> None:
    global _global_client
    _global_client = client
