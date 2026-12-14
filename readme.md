# Silae Connector

Generic connection layer to the **Silae Paie** REST API for Odoo 19.

This module contains **no project-specific business logic**: it knows how to talk
to Silae (authentication, calls, errors, logging). Client-specific integrations
(BIG, others) live in dedicated modules built on top of it.

```
silae_connector/
├── services/silae_client.py   # HTTP client, plain Python (no ORM)
├── models/silae_backend.py    # configuration + client factory
├── models/silae_call_log.py   # call log
└── tests/                     # network-free tests
```

Usage from any module:

```python
backend = self.env['silae.backend'].browse(backend_id)
client = backend._get_client()
dossiers = client.liste_dossiers()
```

---

## 1. The client (`services/silae_client.py`)

### Outside the ORM, on purpose

The client imports nothing from Odoo. As a result it is:

- testable without a database;
- unaware of business concepts (companies, Odoo employees…): it only talks to Silae;
- given its whole configuration (URLs, credentials) at instantiation.

### Authentication

Every business call carries two headers:

| Header                             | Source                                         |
| ---------------------------------- | ---------------------------------------------- |
| `Authorization: Bearer <token>`    | OAuth2 _client credentials_ (Azure AD B2C)     |
| `Ocp-Apim-Subscription-Key: <key>` | API access configuration key provided by Silae |

The token (~1h) is cached **in process memory** (`_TOKEN_CACHES`), keyed by
`dbname:backend_id`, with a 60 s safety margin before expiry. No database write,
no stored token. Each Odoo worker obtains its own token.

### The call loop: `_request()`

| Response            | Likely cause             | Behaviour                                                                          |
| ------------------- | ------------------------ | ---------------------------------------------------------------------------------- |
| 2xx                 | —                        | response returned                                                                  |
| 401                 | expired token            | new token, **once only**; otherwise `SilaeAuthError`                               |
| 5xx / network error | Silae overloaded, outage | retry after 2 s, 10 s, 30 s; otherwise `SilaeServerError` / `SilaeConnectionError` |
| 4xx (except 401)    | invalid data             | **no retry** (same request = same error) → `SilaeApiError`                         |

### Business methods

Each Silae endpoint is a short method (URL + payload + extraction);
all the complexity stays in `_request()`:

```python
def liste_dossiers(self, type_dossiers: int = 0) -> list[dict]:
    data = self.call('/v1/InfosTechniquesDossiers/ListeDossiers', {'typeDossiers': type_dossiers})
    return (data or {}).get('listeDossiers', [])
```

Asynchronous endpoints (`...Asynchrone` + `Statut...`): `call_async()` starts the
task, reads the `guidTache` and polls the status (202 = running, 200 = done).

---

## 2. Errors

### Hierarchy

```
SilaeError                  # anything raised by the connector
├── SilaeConnectionError    # Silae unreachable (network, DNS, timeout)
└── SilaeApiError           # Silae answered with an HTTP error
    ├── SilaeAuthError      # 401: credentials rejected
    └── SilaeServerError    # 5xx persisting after retries
```

Callers pick their reaction based on the type; `except SilaeError` catches everything.

### `ApiErrors` format

Silae returns:

```json
{
  "errors": [
    { "code": "DOSSIER", "message": "Dossier inconnu", "metadata": {} }
  ],
  "recoverable": false,
  "source": "Api"
}
```

`_build_error()` converts it into an exception (`errors`, `recoverable`, `source`,
`raw`) with a readable message: `[HTTP 400] DOSSIER: Dossier inconnu`.
If the body is not JSON, the raw text is kept in `raw`.

### `recoverable: false`

Means **the API configuration is invalid**: API Management flags the
configuration as faulty and **blocks all subsequent calls**.
`exc.is_configuration_error` is then `True` → stop the running synchronisation
and raise an alert instead of failing employee after employee.

The check is `recoverable is False`: a missing field (`None`) is not a configuration error.

---

## 3. The backend (`models/silae_backend.py`)

One `silae.backend` = one connection configuration (e.g. "BIG – Test",
"BIG – Prod").

| Group       | Fields                                                                                                                                |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Connection  | `environment`, `api_url`, `token_url`, `scope`, `timeout`                                                                             |
| Credentials | `client_id`, `client_secret`, `subscription_key` — `groups='base.group_system'` (protected at ORM level, not just hidden in the view) |
| State       | `last_test_date`, `last_test_ok`, `last_test_message`, `call_log_ids`                                                                 |

### Factory: `_get_client()`

Single entry point. Builds a fresh client on every call (configuration always
up to date); what must persist — the token — lives in the cache.
Reads the configuration with `sudo()` so that non-admin users (cron, HR users)
can trigger calls.

### Safeguards

- `write()`: any change to a URL or credential **invalidates the cached token**.
- "Production" environment: Silae URLs and scope pre-filled.
- Constraint: URLs must start with `http(s)://`, **HTTPS mandatory in production**.

### "Test connection" button

Calls `ListeDossiers`, which validates the whole chain in one call: URL, token,
APIM key, account permissions. The number of returned dossiers confirms which
dossiers the account is attached to. The result is **stored on the backend**
(last test trace) and shown as a notification (sticky on error).

### Environments

|            | `api_url`                              | `token_url`                                           |
| ---------- | -------------------------------------- | ----------------------------------------------------- |
| Local mock | `http://silae-api:4010`                | `http://silae-auth:4011/oauth2/v2.0/token`            |
| Production | `https://payroll-api.silae.fr/payroll` | `https://payroll-api-auth.silae.fr/oauth2/v2.0/token` |

The `/payroll` prefix belongs to the base URL; the client appends `/v1/...`.

---

## 4. Call log (`models/silae_call_log.py`)

### Callback

Since the client knows nothing about Odoo, it reports each call through a
callback (`on_call`, `CallInfo` object). The backend provides this callback
(`_make_call_logger()`), which creates a `silae.call.log`.

### Separate cursor

```python
with registry.cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['silae.call.log'].create({...})
```

Without it, a failing call raises an exception → the transaction is rolled back
→ **the log of the failure disappears**, although it is precisely the one we
want to see. The separate cursor commits the log independently.

The closure captures plain values (`backend_id`, `log_payloads`, `registry`),
not the recordset, which is bound to the main transaction's cursor.

### Data protection

- `mask_sensitive()` replaces social security numbers, IBAN, RIB, BIC… with `***`.
- Contents truncated to 20,000 characters.
- `log_payloads = False`: only log endpoint / status / duration.
- Token and secret are never logged.

### Robustness

- A logging failure is caught on the client side: **logging never makes the
  business call fail**.
- `@api.autovacuum` purges logs older than 30 days.

**Known limitation**: one transaction per log entry. Negligible for a button;
to monitor (batch logging) for large synchronisations.

---

## 5. Tests (`tests/`)

### Dependency injection

```python
SilaeClient(..., session=FakeSession(...), sleep=sleeps.append)
```

- `session`: fake session serving prepared responses, in order, and recording
  outgoing calls → no network, no mock, no Silae.
- `sleep`: retries do not block, and requested delays can be asserted.

### Coverage

| Test                                     | Checks                                                          |
| ---------------------------------------- | --------------------------------------------------------------- |
| `test_headers_and_url`                   | URL, `Bearer`, APIM key, `client_credentials` grant             |
| `test_token_is_cached`                   | 2 API calls → only 1 token call                                 |
| `test_401_refreshes_token_once`          | 401 then 200 → token renewed                                    |
| `test_persistent_401_raises_auth_error`  | 401 ×2 → `SilaeAuthError`                                       |
| `test_5xx_retried_with_backoff`          | 503, 500, 200 → waits `[2, 10]`                                 |
| `test_5xx_exhausted_raises_server_error` | 500 ×4 → `SilaeServerError`                                     |
| `test_400_parses_api_errors`             | no retry, `recoverable=false` detected                          |
| `test_mask_sensitive`                    | SSN / IBAN masked, employee number kept                         |
| `TestSilaeBackend`                       | state stored on the backend, notifications, HTTPS in production |

- `TestSilaeClient` inherits from `BaseCase`: no database.
- `TestSilaeBackend` inherits from `TransactionCase`; the client is stubbed
  (`patch.object`): only the backend's responsibility is tested.

### Running the tests

```bash
odoo -d <db> -u silae_connector --test-tags silae --stop-after-init
```

### Not covered

- Actual format of Silae responses: to be validated on the Silae test environment.
- Separate-cursor logging: manual check (log after a failed connection test).

---

## Development environment

An API mock is generated from the Silae swagger with Prism
(see the project's `docker-compose.yml`):

- `silae-api` (port 4010): Silae API, random data;
- `silae-auth` (port 4011): token endpoint.

Switching from the mock to Silae = changing the backend URLs and credentials;
no code change.
