from __future__ import annotations

from typing import Any
from collections.abc import Callable

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import ValidationError

from ..services import (
    CallInfo,
    SilaeClient,
    SilaeError,
    dumps_masked,
    get_token_cache,
    invalidate_token_cache,
)

PROD_API_URL = "https://payroll-api.silae.fr/payroll"
PROD_TOKEN_URL = "https://payroll-api-auth.silae.fr/oauth2/v2.0/token"
PROD_SCOPE = "https://silaecloudb2c.onmicrosoft.com/36658aca-9556-41b7-9e48-77e90b006f34/.default"

CREDENTIAL_FIELDS = {
    "api_url",
    "token_url",
    "client_id",
    "client_secret",
    "scope",
    "subscription_key",
}


class SilaeBackend(models.Model):
    _name = "silae.backend"
    _description = "Backend Silae Paie"
    _inherit = ["mail.thread"]
    _order = "sequence, name"

    name: str = fields.Char(required=True, tracking=True)
    sequence: int = fields.Integer(default=10)
    active: bool = fields.Boolean(default=True)
    environment: str = fields.Selection(
        selection=[
            ("mock", "Mock local"),
            ("test", "Test Silae"),
            ("prod", "Production"),
        ],
        required=True,
        default="mock",
        tracking=True,
    )

    # --- Connection --- #
    api_url: str = fields.Char(
        string="URL API", required=True, default="http://silae-api:4010", tracking=True
    )
    token_url: str = fields.Char(
        string="URL token",
        required=True,
        default="http://silae-auth:4011/oauth2/v2.0/token",
        tracking=True,
    )
    scope: str = fields.Char(default="mock-scope")
    client_id: str = fields.Char(string="Client ID", groups="base.group_system")
    client_secret: str = fields.Char(string="Client Secret", groups="base.group_system")
    subscription_key: str = fields.Char(
        string="Subscription Key (APIM)",
        groups="base.group_system",
        help="API access configuration key, sent in the Ocp-Apim-Subscription-Key header.",
    )
    timeout: int = fields.Integer(string="Timeout (s)", default=30)
    log_payloads: bool = fields.Boolean(
        string="Log content",
        default=True,
        help="Stores requests and responses (masked) in the log. Disable if necessary in a production environment.",
    )

    # --- State --- #
    last_test_date = fields.Datetime(readonly=True)
    last_test_ok: bool = fields.Boolean(readonly=True)
    last_test_message: str = fields.Text(readonly=True)
    call_log_ids = fields.One2many("silae.call.log", "backend_id")
    call_log_count: int = fields.Integer(compute="_compute_call_log_count")

    # ------------------------------------------------------------------ #
    @api.depends("call_log_ids")
    def _compute_call_log_count(self) -> None:
        counts = dict(
            self.env["silae.call.log"]._read_group(
                [("backend_id", "in", self.ids)],
                ["backend_id"],
                ["__count"],
            )
        )
        for backend in self:
            backend.call_log_count = counts.get(backend, 0)

    @api.constrains("api_url", "token_url")
    def _check_urls(self) -> None:
        for backend in self:
            for url in (backend.api_url, backend.token_url):
                if url and not url.startswith(("http://", "https://")):
                    raise ValidationError(_("URLs must begin with http:// ou https://"))
            if backend.environment == "prod" and not backend.api_url.startswith(
                "https://"
            ):
                raise ValidationError(_("HTTPS mandatory in production."))

    @api.onchange("environment")
    def _onchange_environment(self) -> None:
        if self.environment == "prod":
            self.api_url = PROD_API_URL
            self.token_url = PROD_TOKEN_URL
            self.scope = PROD_SCOPE

    def write(self, vals: dict[str, Any]) -> bool:
        if CREDENTIAL_FIELDS & set(vals):
            for backend in self:
                invalidate_token_cache(backend._token_cache_key())
        return super().write(vals)

    # ------------------------------------------------------------------ #
    # Client
    # ------------------------------------------------------------------ #
    def _token_cache_key(self) -> str:
        self.ensure_one()
        return f"{self.env.cr.dbname}:{self.id}"

    def _get_client(self) -> SilaeClient:
        """Single entry point for calling Silae from any module."""
        self.ensure_one()
        backend = self.sudo()
        return SilaeClient(
            api_url=backend.api_url,
            token_url=backend.token_url,
            client_id=backend.client_id or "",
            client_secret=backend.client_secret or "",
            scope=backend.scope or "",
            subscription_key=backend.subscription_key or "",
            token_cache=get_token_cache(self._token_cache_key()),
            timeout=backend.timeout or 30,
            on_call=self._make_call_logger(),
        )

    def _make_call_logger(self) -> Callable[[CallInfo], None]:
        """Log in a separate cursor: the trace survives the caller's rollback."""
        backend_id = self.id
        log_payloads = self.log_payloads
        registry = self.env.registry

        def _log(info: CallInfo) -> None:
            with registry.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                env["silae.call.log"].create(
                    {
                        "backend_id": backend_id,
                        "endpoint": info.endpoint,
                        "method": info.method,
                        "status_code": info.status_code or 0,
                        "duration_ms": info.duration_ms,
                        "success": bool(info.status_code and info.status_code < 400),
                        "request_payload": dumps_masked(info.request_payload)
                        if log_payloads
                        else "",
                        "response_body": dumps_masked(info.response_text)
                        if log_payloads
                        else "",
                        "error_message": info.error[:5000],
                    }
                )

        return _log

    # ------------------------------------------------------------------ #
    # Actions
    # ------------------------------------------------------------------ #
    def action_test_connection(self) -> dict[str, Any]:
        self.ensure_one()
        try:
            dossiers = self._get_client().liste_dossiers()
        except SilaeError as exc:
            self.write(
                {
                    "last_test_date": fields.Datetime.now(),
                    "last_test_ok": False,
                    "last_test_message": str(exc),
                }
            )
            return self._notify(
                _("Connection Failure"), str(exc), "danger", sticky=True
            )

        message = _("%s accessible file(s).", len(dossiers))
        self.write(
            {
                "last_test_date": fields.Datetime.now(),
                "last_test_ok": True,
                "last_test_message": message,
            }
        )
        return self._notify(_("Connexion successful"), message, "success")

    def action_view_call_logs(self) -> dict[str, Any]:
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("log journal"),
            "res_model": "silae.call.log",
            "view_mode": "list,form",
            "domain": [("backend_id", "=", self.id)],
            "context": {"default_backend_id": self.id},
        }

    @staticmethod
    def _notify(
        title: str, message: str, kind: str, sticky: bool = False
    ) -> dict[str, Any]:
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": title,
                "message": message,
                "type": kind,
                "sticky": sticky,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }
