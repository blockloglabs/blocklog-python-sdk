"""Workspace-bound access to collections and documents through Blocklog."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel

if TYPE_CHECKING:
    from blocklog.async_client import AsyncBlocklogClient
    from blocklog.client import BlocklogClient


class ContextCollection(BaseModel):
    id: UUID
    name: str
    metadata: dict[str, Any]


class ContextDocument(BaseModel):
    id: UUID
    collection_id: UUID
    content: str
    metadata: dict[str, Any]


Item = TypeVar("Item")


class ContextPage(BaseModel, Generic[Item]):
    items: list[Item]
    next_cursor: str | None
    has_more: bool
    total_count: int | None = None


def _page_params(
    limit: int,
    cursor: str | None,
    collection_id: UUID | str | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {"limit": limit}
    if cursor is not None:
        params["cursor"] = cursor
    if collection_id is not None:
        params["collection_id"] = str(UUID(str(collection_id)))
    return params


def _document_body(
    collection_id: UUID | str, content: str, name: str | None
) -> dict[str, Any]:
    body = {"collection_id": str(UUID(str(collection_id))), "content": content}
    if name is not None:
        body["name"] = name
    return body


class ContextraClient:
    """Contextra resources authorized by the current Blocklog credential."""

    def __init__(self, client: BlocklogClient) -> None:
        self._client = client

    def list_collections(
        self, *, limit: int = 10, cursor: str | None = None
    ) -> ContextPage[ContextCollection]:
        result = self._client._get(
            "/contextra/collections", params=_page_params(limit, cursor)
        )
        return ContextPage[ContextCollection].model_validate(result)

    def get_collection(self, collection_id: UUID | str) -> ContextCollection:
        return ContextCollection.model_validate(
            self._client._get(f"/contextra/collections/{UUID(str(collection_id))}")
        )

    def create_collection(self, *, name: str) -> ContextCollection:
        return ContextCollection.model_validate(
            self._client._post("/contextra/collections", json={"name": name})
        )

    def list_documents(
        self,
        *,
        collection_id: UUID | str | None = None,
        limit: int = 10,
        cursor: str | None = None,
    ) -> ContextPage[ContextDocument]:
        result = self._client._get(
            "/contextra/documents", params=_page_params(limit, cursor, collection_id)
        )
        return ContextPage[ContextDocument].model_validate(result)

    def get_document(self, document_id: UUID | str) -> ContextDocument:
        return ContextDocument.model_validate(
            self._client._get(f"/contextra/documents/{UUID(str(document_id))}")
        )

    def create_document(
        self, *, collection_id: UUID | str, content: str, name: str | None = None
    ) -> ContextDocument:
        result = self._client._post(
            "/contextra/documents", json=_document_body(collection_id, content, name)
        )
        return ContextDocument.model_validate(result)


class AsyncContextraClient:
    """Async Contextra resources authorized by the current Blocklog credential."""

    def __init__(self, client: AsyncBlocklogClient) -> None:
        self._client = client

    async def list_collections(
        self, *, limit: int = 10, cursor: str | None = None
    ) -> ContextPage[ContextCollection]:
        result = await self._client._get(
            "/contextra/collections", params=_page_params(limit, cursor)
        )
        return ContextPage[ContextCollection].model_validate(result)

    async def get_collection(self, collection_id: UUID | str) -> ContextCollection:
        result = await self._client._get(
            f"/contextra/collections/{UUID(str(collection_id))}"
        )
        return ContextCollection.model_validate(result)

    async def create_collection(self, *, name: str) -> ContextCollection:
        result = await self._client._post("/contextra/collections", json={"name": name})
        return ContextCollection.model_validate(result)

    async def list_documents(
        self,
        *,
        collection_id: UUID | str | None = None,
        limit: int = 10,
        cursor: str | None = None,
    ) -> ContextPage[ContextDocument]:
        result = await self._client._get(
            "/contextra/documents", params=_page_params(limit, cursor, collection_id)
        )
        return ContextPage[ContextDocument].model_validate(result)

    async def get_document(self, document_id: UUID | str) -> ContextDocument:
        result = await self._client._get(
            f"/contextra/documents/{UUID(str(document_id))}"
        )
        return ContextDocument.model_validate(result)

    async def create_document(
        self,
        *,
        collection_id: UUID | str,
        content: str,
        name: str | None = None,
    ) -> ContextDocument:
        result = await self._client._post(
            "/contextra/documents", json=_document_body(collection_id, content, name)
        )
        return ContextDocument.model_validate(result)
