"""Fake HTTP transport fo testing client without connection."""
from __future__ import annotations

import json
from typing import Any


class FakeResponse:
    def __init__(self, status_code: int, body: Any = None) -> None:
        self.status_code = status_code
        self.text = json.dumps(body) if body is not None else ''
        self.content = self.text.encode()

    @property
    def ok(self) -> bool:
        return self.status_code < 400

    def json(self) -> Any:
        if not self.text:
            raise ValueError("empty body")
        return json.loads(self.text)


TOKEN_OK = FakeResponse(200, {'access_token': 'tok', 'token_type': 'Bearer', 'expires_in': 3600})


class FakeSession:
    """Returns responses in order; logs calls."""

    def __init__(self, token_responses: list[FakeResponse], api_responses: list[FakeResponse]) -> None:
        self.token_responses = list(token_responses)
        self.api_responses = list(api_responses)
        self.token_calls: list[dict[str, Any]] = []
        self.api_calls: list[dict[str, Any]] = []

    def post(self, url: str, data: dict[str, Any] | None = None, timeout: int | None = None) -> FakeResponse:
        self.token_calls.append({'url': url, 'data': data})
        return self.token_responses.pop(0)

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.api_calls.append({'method': method, 'url': url, **kwargs})
        return self.api_responses.pop(0)
