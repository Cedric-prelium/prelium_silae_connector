from __future__ import annotations

from typing import Any

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command

from ..services import SilaeError
from ..services.payroll import fetch_payroll, fetch_variable_catalogue

PARAM_COUNTERS = 'silae_connector.counter_codes'


class SilaePayrollImport(models.TransientModel):
    _name = 'silae.payroll.import'
    _description = 'Import salaries from Silae'

    backend_id = fields.Many2one('silae.backend', required=True,
                                 default=lambda self: self.env['silae.backend'].search([], limit=1))
    dossier: str = fields.Char(required=True, help="Silae dossier number (numeroDossier).")
    period = fields.Date(
        required=True,
        default=lambda self: fields.Date.context_today(self).replace(day=1) - relativedelta(months=1),
        help="Any day of the payroll month to import.",
    )
    counter_codes: str = fields.Char(
        string='Counters',
        default=lambda self: self.env['ir.config_parameter'].sudo().get_param(PARAM_COUNTERS, ''),
        help="Silae counter codes to read (StockVar), comma-separated, e.g. leave balances. "
             "Left empty: no counter is read.",
    )

    @api.model
    def default_get(self, fields_list: list[str]) -> dict[str, Any]:
        vals = super().default_get(fields_list)
        if 'dossier' in fields_list and not vals.get('dossier') and vals.get('backend_id'):
            last = self.env['silae.payslip'].search([('backend_id', '=', vals['backend_id'])], limit=1)
            vals['dossier'] = last.dossier or False
        return vals

    def action_import(self) -> dict[str, Any]:
        self.ensure_one()
        period = self.period.replace(day=1)
        try:
            codes = [c.strip() for c in (self.counter_codes or '').split(',') if c.strip()]
            self.env['ir.config_parameter'].sudo().set_param(PARAM_COUNTERS, ','.join(codes))
            result = fetch_payroll(self.backend_id._get_client(), self.dossier, period, codes)
        except SilaeError as exc:
            raise UserError(_("Silae import failed: %s", exc)) from exc

        Payslip = self.env['silae.payslip']
        for data in result.payslips:
            vals = {
                'backend_id': self.backend_id.id,
                'dossier': self.dossier,
                'period': period,
                'employee_number': data.employee_number,
                'employee_name': data.employee_name,
                'employment_id': data.employment_id,
                'job_title': data.job_title,
                'gross': data.gross,
                'net_paid': data.net_paid,
                'employer_contributions': data.employer_contributions,
                'extra_cost': data.extra_cost,
                'raw_payload': data.raw,
                'allocation_ids': [Command.clear()] + [Command.create(a) for a in data.allocations],
                'line_ids': [Command.clear()] + [Command.create(line) for line in data.lines],
                'counter_ids': [Command.clear()] + [Command.create(c) for c in data.counters],
            }
            existing = Payslip.search([
                ('backend_id', '=', self.backend_id.id),
                ('dossier', '=', self.dossier),
                ('period', '=', period),
                ('employee_number', '=', data.employee_number),
                ('employment_id', '=', data.employment_id),
            ], limit=1)
            if existing:
                existing.write(vals)
            else:
                Payslip.create(vals)

        message = _("%(count)s payslip(s) imported for %(dossier)s, %(period)s.",
                    count=len(result.payslips), dossier=self.dossier, period=period.strftime('%m/%Y'))
        if result.errors:
            message += "\n" + _("Errors:") + "\n" + "\n".join(result.errors)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Silae salaries"),
                'message': message,
                'type': 'warning' if result.errors else 'success',
                'sticky': bool(result.errors),
                'next': {
                    'type': 'ir.actions.act_window',
                    'name': _("Salaries by worksite"),
                    'res_model': 'silae.payslip.allocation',
                    'view_mode': 'pivot,list,graph',
                    'views': [(False, 'pivot'), (False, 'list'), (False, 'graph')],
                    'domain': [('dossier', '=', self.dossier), ('period', '=', period)],
                },
            },
        }

    def action_import_catalogue(self) -> dict[str, Any]:
        """Import the variables configured on the dossier (ListeVariablesASaisir)."""
        self.ensure_one()
        try:
            variables = fetch_variable_catalogue(self.backend_id._get_client(), self.dossier)
        except SilaeError as exc:
            raise UserError(_("Silae import failed: %s", exc)) from exc

        Variable = self.env['silae.variable']
        existing = {v.name: v for v in Variable.search([
            ('backend_id', '=', self.backend_id.id), ('dossier', '=', self.dossier),
        ])}
        for vals in variables:
            record = existing.pop(vals['name'], None)
            if record:
                record.write(vals)
            else:
                Variable.create({**vals, 'backend_id': self.backend_id.id, 'dossier': self.dossier})
        if existing:  # no longer configured in Silae
            Variable.browse([v.id for v in existing.values()]).unlink()

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Silae variables"),
                'message': _("%(count)s variable(s) imported for %(dossier)s.",
                             count=len(variables), dossier=self.dossier),
                'type': 'success',
                'next': {
                    'type': 'ir.actions.act_window',
                    'name': _("Payroll variables"),
                    'res_model': 'silae.variable',
                    'view_mode': 'list',
                    'views': [(False, 'list')],
                    'domain': [('dossier', '=', self.dossier)],
                },
            },
        }
