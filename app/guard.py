"""What the app does against misuse: a size limit, response headers and a brake on password guessing."""

from __future__ import annotations

import time
from collections import OrderedDict, deque

MAX_BODY = 2_000_000        # bytes; the largest thing anyone needs to send is a 1 MB file

# Nothing on the pages is loaded from elsewhere and no script is written into the HTML,
# so a script that somebody smuggles into a name or a prompt doesn't run.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


class Guard:
    """ASGI middleware. Refuses large bodies, also when the client doesn't say how large they are."""

    def __init__(self, app, https: bool = False):
        self.app = app
        self.headers = {b"x-content-type-options": b"nosniff", b"x-frame-options": b"DENY",
                        b"referrer-policy": b"same-origin"}         # an invite link must not leak to other sites
        if https:
            self.headers[b"strict-transport-security"] = b"max-age=31536000"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        extra = dict(self.headers)
        if not scope["path"].startswith("/api/docs"):               # that page loads its viewer from a CDN
            extra[b"content-security-policy"] = CSP.encode()
        started = False

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message = {**message, "headers": [*message.get("headers", []), *extra.items()]}
            await send(message)

        async def refuse():
            body = b'{"detail":"Request is too large."}'
            await send_with_headers({"type": "http.response.start", "status": 413, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                (b"connection", b"close")]})
            await send({"type": "http.response.body", "body": body})

        said = dict(scope["headers"]).get(b"content-length", b"0")
        if not said.isdigit() or int(said) > MAX_BODY:
            return await refuse()
        got = 0

        async def limited_receive():
            nonlocal got
            message = await receive()
            if message["type"] == "http.request":
                got += len(message.get("body", b""))
                if got > MAX_BODY:
                    raise TooLarge
            return message

        try:
            await self.app(scope, limited_receive, send_with_headers)
        except TooLarge:
            if not started:
                await refuse()


class TooLarge(Exception):
    pass


class Throttle:
    """At most `limit` events per key in `window` seconds. Kept in memory: the app is one process, and a
    restart only means that the counting starts again."""

    def __init__(self, limit: int, window: float, max_keys: int = 10_000, clock=time.monotonic):
        self.limit, self.window, self.max_keys, self.clock = limit, window, max_keys, clock
        self.seen: OrderedDict[str, deque] = OrderedDict()

    def _recent(self, key: str) -> deque:
        q = self.seen.get(key) or deque()
        while q and q[0] <= self.clock() - self.window:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.limit

    def add(self, key: str) -> None:
        q = self._recent(key)
        q.append(self.clock())
        self.seen[key] = q
        self.seen.move_to_end(key)
        while len(self.seen) > self.max_keys:
            self.seen.popitem(last=False)

    def clear(self, key: str) -> None:
        self.seen.pop(key, None)
