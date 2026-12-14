from __future__ import annotations

from datetime import timedelta

from odoo import api, fields, models


class SilaeCallLog(models.Model):
    _name = 'silae.call.log'
    _description = 'Journal des appels Silae'
    _order = 'id desc'
    _rec_name = 'endpoint'

    RETENTION_DAYS = 30

    backend_id = fields.Many2one('silae.backend', required=True, ondelete='cascade', index=True)
    endpoint: str = fields.Char(required=True, index=True)
    method: str = fields.Char()
    status_code: int = fields.Integer(string='HTTP status')
    success: bool = fields.Boolean(index=True)
    duration_ms: int = fields.Integer(string='Duration (ms)')
    request_payload: str = fields.Text(string='Request')
    response_body: str = fields.Text(string='Response')
    error_message: str = fields.Text(string='Error')

    @api.autovacuum
    def _gc_old_logs(self) -> None:
        limit = fields.Datetime.now() - timedelta(days=self.RETENTION_DAYS)
        self.search([('create_date', '<', limit)]).unlink()
