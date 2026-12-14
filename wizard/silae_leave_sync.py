from __future__ import annotations

from typing import Any

from dateutil.relativedelta import relativedelta

from odoo import _, fields, models


class SilaeLeaveSync(models.TransientModel):
    _name = 'silae.leave.sync'
    _description = 'Synchronise time off with Silae'

    company_ids = fields.Many2many('res.company', string='Companies',
                                   default=lambda self: self.env.companies,
                                   help="Branches are included.")
    date_from = fields.Date(required=True,
                            default=lambda self: fields.Date.context_today(self).replace(day=1) - relativedelta(months=1))
    date_to = fields.Date(required=True,
                          default=lambda self: fields.Date.context_today(self).replace(day=1)
                          + relativedelta(months=2, days=-1))
    pending_count: int = fields.Integer(compute='_compute_pending_count')

    def _compute_pending_count(self) -> None:
        count = self.env['hr.leave'].sudo().search_count([
            ('silae_state', '=', 'to_sync'), ('silae_origin', '=', 'odoo'),
        ])
        for wizard in self:
            wizard.pending_count = count

    def action_push(self) -> dict[str, Any]:
        leaves = self.env['hr.leave'].sudo().search([
            ('silae_state', '=', 'to_sync'), ('silae_origin', '=', 'odoo'),
            ('employee_id.company_id', 'child_of', self.company_ids.ids),
        ])
        stats = leaves._silae_push()
        return self._notify(
            _("%(synced)s time off sent to Silae, %(errors)s in error.", **stats),
            'warning' if stats['errors'] else 'success',
        )

    def action_pull(self) -> dict[str, Any]:
        stats = self.env['hr.leave']._silae_pull(self.company_ids, self.date_from, self.date_to)
        message = _("%(created)s imported, %(cancelled)s cancelled, %(requeued)s to send again.",
                    created=stats['created'], cancelled=stats['cancelled'], requeued=stats['requeued'])
        if stats['errors']:
            message += "\n" + "\n".join(map(str, stats['errors']))
        return self._notify(message, 'warning' if stats['errors'] else 'success')

    @staticmethod
    def _notify(message: str, kind: str) -> dict[str, Any]:
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Silae time off"),
                'message': message,
                'type': kind,
                'sticky': kind != 'success',
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
