"""Hunar Voice Agents API client.

Endpoints and field names follow https://api.voice.hunar.ai/docs/external/ (read 23 Dec 2026).
The key is only ever sent in the X-API-Key header; it is never logged or returned to the browser.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time

import httpx


AGENT_TIMEOUT = 240  # seconds; Hunar writes the whole prompt while we wait, which has taken over a minute


class HunarError(Exception):
    def __init__(self, status: int, message: str, retryable: bool = False):
        super().__init__(message)
        self.status, self.message, self.retryable = status, message, retryable


class HunarUnreachable(Exception):
    """No answer from Hunar, so we cannot tell whether the request took effect."""


class HunarClient:
    def __init__(self, base_url: str, api_key: str, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(base_url=base_url, headers={"X-API-Key": api_key},
                                      timeout=60, transport=transport)

    async def _send(self, method: str, path: str, **kw) -> dict | list:
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise HunarUnreachable(f"Could not reach Hunar ({type(exc).__name__}).") from exc
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400:
            body = body if isinstance(body, dict) else {}
            details = "; ".join(f"{d.get('field_name')}: {d.get('error_msg')}"
                                for d in body.get("details") or [] if isinstance(d, dict))
            message = body.get("message") or f"Hunar returned {r.status_code}."
            raise HunarError(r.status_code, f"{message} {details}".strip(), bool(body.get("retryable")))
        return body

    async def find_agent(self, name: str) -> dict | None:
        page = 1
        while True:
            body = await self._send("GET", "/agents/", params={"page": page})
            for agent in body["results"]:
                if agent["name"] == name:
                    return agent
            if not body.get("next"):
                return None
            page += 1

    async def get_agent(self, agent_id: str) -> dict:
        return await self._send("GET", f"/agents/{agent_id}/")

    async def create_agent(self, spec: dict) -> dict:
        return await self._send("POST", "/agents/", json=spec, timeout=AGENT_TIMEOUT)

    async def update_agent(self, agent_id: str, spec: dict) -> dict:
        return await self._send("PUT", f"/agents/{agent_id}/", json=spec, timeout=AGENT_TIMEOUT)

    async def save_agent(self, spec: dict, attempts: int = 3) -> dict:
        """Make Hunar's agent of this name match `spec`, creating it if needed.

        A slow request can time out after Hunar has saved the agent. Looking it up before every
        attempt means that is noticed, and never creates a duplicate.
        """
        same = lambda a, b: str(a or "").strip() == str(b or "").strip()
        for left in reversed(range(attempts)):
            try:
                existing = await self.find_agent(spec["name"])
                if not existing:
                    return await self.create_agent(spec)
                saved = await self.get_agent(existing["id"])
                if (saved.get("agent_prompt") and set(spec["result_schema"]) <= set(saved.get("result_schema") or {}) | set(saved.get("result_variables") or [])
                        and all(same(saved.get(k), spec[k]) for k in ("introduction", "objective", "reference_information"))):
                    return saved
                return await self.update_agent(existing["id"], spec)
            except HunarUnreachable:
                if not left:
                    raise
            except HunarError as exc:
                if not left or not exc.retryable:
                    raise

    async def create_call(self, payload: dict) -> dict:
        return await self._send("POST", "/calls/", json=payload)

    async def get_call(self, call_id: str) -> dict:
        return await self._send("GET", f"/calls/{call_id}/")

    async def find_call(self, agent_id: str, request_id: str) -> dict | None:
        """Look for a call we may already have placed, so a lost reply never dials twice."""
        body = await self._send("GET", "/calls/", params={"agent_id": agent_id, "page_size": 200})
        return next((c for c in body["results"] if c.get("request_id") == request_id), None)

    async def list_numbers(self) -> list[dict]:
        return (await self._send("GET", "/numbers/"))["results"]


def sign(api_key: str, body: bytes, timestamp: str) -> str:
    mac = hmac.new(api_key.encode(), f"{timestamp.strip()}.".encode() + body, hashlib.sha256)
    return base64.b64encode(mac.digest()).decode()


def signature_ok(api_key: str, body: bytes, signature: str | None, timestamp: str | None,
                 tolerance: int = 300) -> bool:
    """Check X-Hunar-Signature as documented: HMAC-SHA256 over '{timestamp}.{raw body}'."""
    if not (api_key and signature and timestamp and timestamp.strip().isdigit()):
        return False
    if abs(time.time() - int(timestamp)) > tolerance:
        return False
    expected = sign(api_key, body, timestamp)
    return any(hmac.compare_digest(expected, s.strip()) for s in signature.split(","))
