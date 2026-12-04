"""Mount behind the Console host's existing authenticated same-origin session.

One instance belongs to one host process. Restart discards outstanding grants.
The host registers requests from trusted job execution, never from the browser.
"""

import json
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse


@dataclass(frozen=True)
class Binding:
    viewer: str
    realm: str
    job: str
    requester: str
    request_id: str
    origin: str
    lease: str
    observation: str
    username_required: bool
    expires: float


@dataclass
class Pending:
    binding: Binding
    ticket: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    phase: str = "pending"


def reply(status, **body):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


class OwnerHandoffs:
    def __init__(self, console_origin, authenticate, verify, deliver, clock=time.time):
        self.router = APIRouter()
        self.pending = {}
        self.clock = clock
        self.authenticate = authenticate
        self.verify: Callable[[Binding], Awaitable[bool]] = verify
        self.deliver = deliver
        self.console_origin = console_origin
        self.router.add_api_route("/owner/sign-in", self.view, methods=["GET"])
        self.router.add_api_route("/owner/sign-in", self.consume, methods=["POST"])

    def register(self, binding):
        if not 0 < binding.expires - self.clock() <= 300:
            raise ValueError("Owner request requires an expiry within five minutes")
        if not all(
            (
                binding.viewer,
                binding.realm,
                binding.job,
                binding.requester,
                binding.request_id,
                binding.origin,
                binding.lease,
                binding.observation,
            )
        ):
            raise ValueError("Missing trusted job binding")
        # Expired tickets can never be admitted, including after a host restart.
        for key, item in list(self.pending.items()):
            if self.clock() >= item.binding.expires:
                del self.pending[key]
        if binding.request_id in self.pending:
            raise ValueError("Request already registered")
        self.pending[binding.request_id] = Pending(binding)

    async def view(self, request: Request):
        # The authentication callback returns the server-resolved principal and realm.
        scope = await self.authenticate(request)
        if not scope:
            return reply(401)
        cards = []
        for item in list(self.pending.values()):
            b = item.binding
            if (b.viewer, b.realm) != scope:
                continue
            if self.clock() >= b.expires:
                continue
            if item.phase == "pending" and not await self.verify(b):
                continue
            if self.clock() >= b.expires:
                continue
            card = {
                "id": b.request_id,
                "realm": b.realm,
                "job": b.job,
                "requester": b.requester,
                "origin": b.origin,
                "expires": b.expires,
                "username": b.username_required,
                "phase": item.phase,
            }
            if item.phase == "pending":
                card["ticket"] = item.ticket
            cards.append(card)
        return reply(200, requests=cards)

    async def consume(self, request: Request):
        if (
            request.headers.get("origin") != self.console_origin
            or request.headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            return reply(403)
        scope = await self.authenticate(request)
        if not scope:
            return reply(404)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 32768:
                return reply(413)
            raw.extend(chunk)
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            return reply(400)
        if type(body) is not dict or set(body) != {"id", "ticket", "username", "secret"}:
            return reply(400)
        if not all(isinstance(body[k], str) for k in ("id", "ticket", "secret")):
            return reply(400)
        item = self.pending.get(body["id"])
        if not item or (item.binding.viewer, item.binding.realm) != scope:
            return reply(404)
        b = item.binding
        if (
            not body["ticket"].isascii()
            or not secrets.compare_digest(item.ticket, body["ticket"])
            or item.phase != "pending"
            or self.clock() >= b.expires
        ):
            return reply(409)
        if (
            not 0 < len(body["secret"]) <= 16384
            or (
                b.username_required
                and not (isinstance(body["username"], str) and 0 < len(body["username"]) <= 1024)
            )
            or (not b.username_required and body["username"] is not None)
        ):
            return reply(400)
        if not await self.verify(b) or await self.authenticate(request) != scope:
            return reply(409)
        # No await between the final checks and claiming this single-process grant.
        if item.phase != "pending" or self.clock() >= b.expires:
            return reply(409)
        item.phase = "unknown"
        try:
            # Private delivery must revalidate the binding at the effect boundary.
            await self.deliver(b, body["username"], body["secret"])
        except Exception:  # noqa: BLE001 - delivery errors can contain private guest data
            return reply(409)
        item.phase = "delivered"
        return reply(200, phase=item.phase)
