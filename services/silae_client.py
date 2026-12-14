"""HTTP client for the Silae Paie REST API.

A module intentionally independent of the Odoo ORM: testable in isolation, reusable.

- Authentication: OAuth2 client credentials (Azure AD B2C) + APIM header.
- Token cached in process memory (keyed by backend); refreshed upon expiration or a 401 response (at most once per call).
- Retries with backoff for network errors and 5xx status codes.
- Silae errors (ApiErrors) converted into typed exceptions.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import requests

_logger = logging.getLogger(__name__)

SENSITIVE_KEYS = frozenset({
    'numerosecuritesociale', 'numeross', 'iban', 'iban2', 'iban3',
    'rib', 'rib2', 'rib3', 'bic', 'bic2', 'bic3',
    'client_secret', 'access_token', 'motdepasse',
})


# --------------------------------------------------------------------------- #
# Exceptions
# --------------------------------------------------------------------------- #
class SilaeError(Exception):
    """Generic Silae connector error."""


class SilaeConnectionError(SilaeError):
    """Silae unreachable (network, DNS, timeout) after retries."""


class SilaeApiError(SilaeError):
    """HTTP error returned by the API (ApiErrors body)."""

    def __init__(
        self,
        status_code: int,
        errors: list[dict[str, Any]] | None = None,
        recoverable: bool | None = None,
        source: str | None = None,
        raw: str = '',
    ) -> None:
        self.status_code = status_code
        self.errors = errors or []
        self.recoverable = recoverable
        self.source = source
        self.raw = raw
        details = '; '.join(
            f"{e.get('code') or '?'}: {e.get('message') or ''}".strip()
            for e in self.errors
        ) or raw[:500] or 'no details'
        super().__init__(f"[HTTP {status_code}] {details}")

    @property
    def is_configuration_error(self) -> bool:
        """recoverable=false : invalid API conf, APIM blocks the rest."""
        return self.recoverable is False


class SilaeAuthError(SilaeApiError):
    """Authentication failure (token rejected or could not be obtained)"""


class SilaeServerError(SilaeApiError):
    """Persistent server error (5xx) after retries."""


# --------------------------------------------------------------------------- #
# Token cache & helpers
# --------------------------------------------------------------------------- #
@dataclass
class TokenCache:
    access_token: str | None = None
    expires_at: float = 0.0

    def is_valid(self, margin: int = 60) -> bool:
        return bool(self.access_token) and time.time() < self.expires_at - margin

    def clear(self) -> None:
        self.access_token = None
        self.expires_at = 0.0


_TOKEN_CACHES: dict[str, TokenCache] = {}
_TOKEN_LOCK = threading.Lock()


def get_token_cache(key: str) -> TokenCache:
    with _TOKEN_LOCK:
        return _TOKEN_CACHES.setdefault(key, TokenCache())


def invalidate_token_cache(key: str) -> None:
    with _TOKEN_LOCK:
        _TOKEN_CACHES.pop(key, None)


def mask_sensitive(data: Any) -> Any:
    """Recursively masks sensitive fields (NIR, IBAN, etc.) prior to logging."""
    if isinstance(data, dict):
        return {
            k: '***' if str(k).lower() in SENSITIVE_KEYS and v else mask_sensitive(v)
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [mask_sensitive(v) for v in data]
    return data


@dataclass
class CallInfo:
    """Trace of an HTTP call, passed to the on_call callback."""
    endpoint: str
    method: str
    status_code: int | None
    duration_ms: int
    request_payload: Any = None
    response_text: str = ''
    error: str = ''


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class SilaeClient:
    RETRY_STATUSES = frozenset({500, 502, 503, 504})
    TOKEN_ENDPOINT_LABEL = 'oauth2/token'

    def __init__(
        self,
        *,
        api_url: str,
        token_url: str,
        client_id: str,
        client_secret: str,
        scope: str,
        subscription_key: str,
        token_cache: TokenCache | None = None,
        session: requests.Session | None = None,
        timeout: int = 30,
        max_retries: int = 3,
        backoff: tuple[float, ...] = (2, 10, 30),
        on_call: Callable[[CallInfo], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_url = api_url.rstrip('/')
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.scope = scope
        self.subscription_key = subscription_key
        self.token_cache = token_cache or TokenCache()
        self.session = session or requests.Session()
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff = backoff
        self.on_call = on_call
        self._sleep = sleep

    # ----------------------------------------------------------------- auth
    def _fetch_token(self) -> str:
        data = {
            'grant_type': 'client_credentials',
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'scope': self.scope,
        }
        start = time.monotonic()
        try:
            resp = self.session.post(self.token_url, data=data, timeout=self.timeout)
        except requests.RequestException as exc:
            self._notify(CallInfo(self.TOKEN_ENDPOINT_LABEL, 'POST', None,
                                  self._ms(start), error=str(exc)))
            raise SilaeConnectionError(f"Authentication server unreachable : {exc}") from exc

        self._notify(CallInfo(self.TOKEN_ENDPOINT_LABEL, 'POST', resp.status_code, self._ms(start),
                              error='' if resp.ok else resp.text[:1000]))
        if not resp.ok:
            raise SilaeAuthError(resp.status_code, raw=resp.text)
        try:
            body = resp.json()
            token = body['access_token']
        except (ValueError, KeyError) as exc:
            raise SilaeAuthError(resp.status_code, raw=f"invalid token response : {resp.text[:500]}") from exc

        self.token_cache.access_token = token
        self.token_cache.expires_at = time.time() + int(body.get('expires_in', 3600))
        return token

    def _get_token(self, force: bool = False) -> str:
        if force:
            self.token_cache.clear()
        if self.token_cache.is_valid():
            return self.token_cache.access_token  # type: ignore[return-value]
        return self._fetch_token()

    # -------------------------------------------------------------- transport
    def _request(
        self,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        method: str = 'POST',
        params: dict[str, Any] | None = None,
    ) -> requests.Response:
        """Executes the call with authentication, retries on 5xx/network errors, and refreshes the token upon receiving a 401.

        Returns the raw response if the status is 2xx; otherwise, raises a SilaeError.
        """
        url = f"{self.api_url}/{endpoint.lstrip('/')}"
        attempt = 0
        force_refresh = False
        auth_retried = False

        while True:
            headers = {
                'Authorization': f'Bearer {self._get_token(force=force_refresh)}',
                'Ocp-Apim-Subscription-Key': self.subscription_key,
                'Accept': 'application/json',
            }
            force_refresh = False
            start = time.monotonic()
            try:
                resp = self.session.request(
                    method, url,
                    json=payload if method != 'GET' else None,
                    params=params, headers=headers, timeout=self.timeout,
                )
            except requests.RequestException as exc:
                self._notify(CallInfo(endpoint, method, None, self._ms(start), payload, error=str(exc)))
                if attempt < self.max_retries:
                    self._wait(attempt)
                    attempt += 1
                    continue
                raise SilaeConnectionError(f"Silae API unreachable ({endpoint}) : {exc}") from exc

            self._notify(CallInfo(
                endpoint, method, resp.status_code, self._ms(start), payload,
                response_text=resp.text if resp.ok else '',
                error='' if resp.ok else resp.text[:2000],
            ))

            if resp.status_code == 401 and not auth_retried:
                auth_retried = True
                force_refresh = True
                continue
            if resp.status_code in self.RETRY_STATUSES and attempt < self.max_retries:
                self._wait(attempt)
                attempt += 1
                continue
            if resp.status_code >= 400:
                raise self._build_error(resp)
            return resp

    def call(
        self,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        method: str = 'POST',
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Generic call: returns the decoded JSON (None if the body is empty)."""
        resp = self._request(endpoint, payload, method, params)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise SilaeApiError(resp.status_code, raw=f"Not a JSON response : {resp.text[:500]}") from exc

    def call_async(
        self,
        endpoint: str,
        status_endpoint: str,
        payload: dict[str, Any] | None = None,
        poll_interval: float = 5,
        max_wait: float = 600,
    ) -> dict[str, Any]:
        """Endpoints *Asynchronous: initiates the task, then polls for its status.

        According to the Swagger documentation: the status returns 202 while the task is running, and 200 once it is complete.
        """
        started = self.call(endpoint, payload) or {}
        guid = started.get('guidTache')
        if not guid:
            raise SilaeApiError(202, raw=f"guidTache absent de la réponse : {started}")

        deadline = time.monotonic() + max_wait
        while True:
            resp = self._request(status_endpoint, method='GET', params={'guidTache': guid})
            body = resp.json() if resp.content else {}
            if resp.status_code == 200:
                if body.get('messageErreur'):
                    raise SilaeApiError(200, raw=body['messageErreur'])
                return body
            if time.monotonic() > deadline:
                raise SilaeError(f"Tâche asynchrone {guid} non terminée après {max_wait}s")
            self._sleep(poll_interval)

    # ------------------------------------------------------------ endpoints
    def liste_dossiers(self, type_dossiers: int = 0) -> list[dict[str, Any]]:
        data = self.call('/v1/InfosTechniquesDossiers/ListeDossiers', {'typeDossiers': type_dossiers})
        return (data or {}).get('listeDossiers', [])

    # -------------------------------------------------------------- helpers
    def _build_error(self, resp: requests.Response) -> SilaeApiError:
        errors: list[dict[str, Any]] = []
        recoverable: bool | None = None
        source: str | None = None
        try:
            body = resp.json()
            if isinstance(body, dict):
                errors = body.get('errors') or []
                recoverable = body.get('recoverable')
                source = body.get('source')
        except ValueError:
            pass

        if resp.status_code == 401:
            cls: type[SilaeApiError] = SilaeAuthError
        elif resp.status_code >= 500:
            cls = SilaeServerError
        else:
            cls = SilaeApiError
        return cls(resp.status_code, errors, recoverable, source, raw=resp.text)

    def _wait(self, attempt: int) -> None:
        delay = self.backoff[min(attempt, len(self.backoff) - 1)]
        _logger.warning("Silae : new try in %ss (try %s)", delay, attempt + 1)
        self._sleep(delay)

    def _notify(self, info: CallInfo) -> None:
        if not self.on_call:
            return
        try:
            self.on_call(info)
        except Exception:  # The log must never break the business call.
            _logger.exception("Silae: call logging failure %s", info.endpoint)

    @staticmethod
    def _ms(start: float) -> int:
        return int((time.monotonic() - start) * 1000)


def dumps_masked(data: Any, limit: int = 20000) -> str:
    """Serializes a masked and truncated payload/response for the log."""
    if data in (None, ''):
        return ''
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return data[:limit]
    return json.dumps(mask_sensitive(data), ensure_ascii=False, indent=1)[:limit]
