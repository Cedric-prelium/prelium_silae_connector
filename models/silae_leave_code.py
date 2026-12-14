from __future__ import annotations

from odoo import api, fields, models


class SilaeLeaveCode(models.Model):
    """Mapping between an Odoo time off type and a Silae absence code, per dossier.

    Silae absence codes are configured per dossier (collective agreement, payroll plan):
    there is no API to list them, they come from the client's payroll manager.
    """
    _name = 'silae.leave.code'
    _description = 'Silae absence code'
    _order = 'dossier, leave_type_id'
    _rec_name = 'code'

    dossier: str = fields.Char(required=True, index=True, help="Silae dossier number (numeroDossier).")
    leave_type_id = fields.Many2one('hr.leave.type', string='Time off type', required=True, ondelete='cascade')
    code: str = fields.Char(string='Silae code', required=True, help="codeAbsence in Silae.")
    active: bool = fields.Boolean(default=True)

    _uniq_dossier_code = models.Constraint(
        'UNIQUE(dossier, code)', 'This Silae code is already mapped in this dossier.',
    )
    _uniq_dossier_type = models.Constraint(
        'UNIQUE(dossier, leave_type_id)', 'This time off type is already mapped in this dossier.',
    )

    @api.model
    def _code_for(self, dossier: str, leave_type: models.Model) -> str | None:
        line = self.search([('dossier', '=', dossier), ('leave_type_id', '=', leave_type.id)], limit=1)
        return line.code or None

    @api.model
    def _type_for(self, dossier: str, code: str) -> models.Model:
        return self.search([('dossier', '=', dossier), ('code', '=', code)], limit=1).leave_type_id
