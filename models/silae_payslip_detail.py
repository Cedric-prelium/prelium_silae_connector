from __future__ import annotations

from odoo import fields, models


class SilaePayslip(models.Model):
    _inherit = 'silae.payslip'

    line_ids = fields.One2many('silae.payslip.line', 'payslip_id', string='Payslip lines')
    counter_ids = fields.One2many('silae.payslip.counter', 'payslip_id', string='Counters')


class SilaePayslipLine(models.Model):
    """One rubric of a computed Silae payslip (salary, bonus, variable, contribution...), as read."""
    _name = 'silae.payslip.line'
    _description = 'Silae payslip line'
    _order = 'payslip_id, sequence'
    _rec_name = 'label'

    payslip_id = fields.Many2one('silae.payslip', required=True, ondelete='cascade', index=True)
    sequence: int = fields.Integer()
    code: str = fields.Char(index=True, help="codeLibelle in Silae.")
    label: str = fields.Char()
    base_employee: float = fields.Float(string='Employee base', digits=(16, 4))
    rate_employee: float = fields.Float(string='Employee rate/amount', digits=(16, 4))
    amount_employee: float = fields.Float(string='Employee amount', digits=(16, 2))
    base_employer: float = fields.Float(string='Employer base', digits=(16, 4))
    rate_employer: float = fields.Float(string='Employer rate/amount', digits=(16, 4))
    amount_employer: float = fields.Float(string='Employer amount', digits=(16, 2))
    ducs_code: str = fields.Char(string='DUCS code')
    mark_1: str = fields.Char(string='Mark 1')
    mark_2: str = fields.Char(string='Mark 2')
    date_from = fields.Date(string='From')
    date_to = fields.Date(string='To')

    period = fields.Date(related='payslip_id.period', store=True, index=True)
    dossier: str = fields.Char(related='payslip_id.dossier', store=True)
    employee_number: str = fields.Char(related='payslip_id.employee_number', store=True)
    employee_name: str = fields.Char(related='payslip_id.employee_name', store=True, string='Employee')


class SilaePayslipCounter(models.Model):
    """Value of a Silae counter (StockVar) at the payslip period, e.g. a leave balance."""
    _name = 'silae.payslip.counter'
    _description = 'Silae payslip counter'
    _order = 'payslip_id, code'
    _rec_name = 'code'

    payslip_id = fields.Many2one('silae.payslip', required=True, ondelete='cascade', index=True)
    code: str = fields.Char(required=True, index=True)
    value: float = fields.Float(digits=(16, 4))

    period = fields.Date(related='payslip_id.period', store=True, index=True)
    employee_name: str = fields.Char(related='payslip_id.employee_name', store=True, string='Employee')


class SilaeVariable(models.Model):
    """Variable configured on a Silae dossier (ListeVariablesASaisir catalogue)."""
    _name = 'silae.variable'
    _description = 'Silae payroll variable'
    _order = 'dossier, family, name'

    backend_id = fields.Many2one('silae.backend', required=True, ondelete='cascade', index=True)
    dossier: str = fields.Char(required=True, index=True)
    name: str = fields.Char(string='Code', required=True)
    family: str = fields.Char()
    label: str = fields.Char()
    short_label: str = fields.Char()
    variable_type: int = fields.Integer(string='Type')
    value_format: str = fields.Char(string='Format')
    options: str = fields.Text()
    hidden: bool = fields.Boolean()

    _uniq_variable = models.Constraint(
        'UNIQUE(backend_id, dossier, name)', 'This variable already exists for this dossier.',
    )
