from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

log = logging.getLogger(__name__)


class AtollError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AtollClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> AtollClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                resp = await self._client.request(
                    method,
                    path,
                    json=json_body,
                    files=files,
                    data=data,
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt + 1 < self.max_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                raise AtollError(f"Atoll request failed for {path}: {exc}") from exc

            if resp.status_code >= 500 and attempt + 1 < self.max_retries:
                await asyncio.sleep(0.5 * (2**attempt))
                continue

            if resp.status_code >= 400:
                detail = resp.text.strip()[:500]
                raise AtollError(
                    f"Atoll API {path} returned HTTP {resp.status_code}: {detail}",
                    status_code=resp.status_code,
                )

            payload = resp.json()
            if isinstance(payload, dict):
                return payload
            return {"data": payload}

        raise AtollError(f"Atoll request failed for {path}: {last_exc}")

    async def profile_get(self) -> dict[str, Any]:
        return await self._request("POST", "/api/profile_get", json_body={})

    async def upload_media(
        self,
        data: bytes,
        filename: str,
        mime_type: str,
        alt: str = "",
    ) -> dict[str, Any]:
        form_data = {"alt": alt} if alt else {}
        files = {"file": (filename, data, mime_type)}
        return await self._request("POST", "/api/upload", files=files, data=form_data)

    async def post_create(
        self,
        content: str,
        *,
        media: list[str] | None = None,
        refs: list[dict[str, str]] | None = None,
        published_at: str | None = None,
        audience: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if content:
            body["content"] = content
        if media:
            body["media"] = media
        if refs:
            body["refs"] = refs
        if published_at:
            body["published_at"] = published_at
        if audience:
            body["audience"] = audience
        return await self._request("POST", "/api/post_create", json_body=body)

    async def post_update(
        self,
        url: str,
        *,
        content: str | None = None,
        media: list[str] | None = None,
        quotes: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"url": url}
        if content is not None:
            body["content"] = content
        if media is not None:
            body["media"] = media
        if quotes is not None:
            body["quotes"] = quotes
        return await self._request("POST", "/api/post_update", json_body=body)

    async def post_list(
        self,
        *,
        only: str = "",
        before: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"limit": limit}
        if only:
            body["only"] = only
        if before:
            body["before"] = before
        return await self._request("POST", "/api/post_list", json_body=body)

    async def notifications_list(
        self,
        *,
        before: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"limit": limit}
        if before:
            body["before"] = before
        return await self._request("POST", "/api/notifications_list", json_body=body)
