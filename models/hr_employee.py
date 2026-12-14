from __future__ import annotations

from odoo import fields, models


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    silae_employee_number: str = fields.Char(
        string='Silae employee number', groups='hr.group_hr_user', copy=False, index=True,
        help="matriculeSalarie in Silae. Required to synchronise this employee's time off.",
    )
