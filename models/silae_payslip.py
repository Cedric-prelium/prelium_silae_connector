from __future__ import annotations

from odoo import api, fields, models

from ..services.payroll import UNALLOCATED


class SilaePayslip(models.Model):
    """Salary paid to one employee for one month, as read from Silae (staging, read-only)."""
    _name = 'silae.payslip'
    _description = 'Silae payslip'
    _order = 'period desc, dossier, employee_name'
    _rec_name = 'employee_name'

    backend_id = fields.Many2one('silae.backend', required=True, ondelete='cascade', index=True)
    dossier: str = fields.Char(required=True, index=True)
    period = fields.Date(required=True, index=True, help="First day of the payroll month.")
    employee_number: str = fields.Char(string='Employee number', required=True, index=True)
    employee_name: str = fields.Char(string='Employee')
    employment_id: int = fields.Integer(string='Employment ID')
    job_title: str = fields.Char(string='Job')

    gross: float = fields.Float(digits=(16, 2))
    net_paid: float = fields.Float(string='Net paid', digits=(16, 2))
    employer_contributions: float = fields.Float(string='Employer contributions', digits=(16, 2))
    extra_cost: float = fields.Float(string='Extra cost', digits=(16, 2))
    total_cost: float = fields.Float(
        string='Employer cost', digits=(16, 2), compute='_compute_total_cost', store=True,
        help="Gross + employer contributions + extra cost.",
    )

    allocation_ids = fields.One2many('silae.payslip.allocation', 'payslip_id', string='Worksite allocation')
    allocated_pct: float = fields.Float(string='Allocated %', compute='_compute_allocated_pct', store=True)
    raw_payload: str = fields.Text(string='Silae response')

    _uniq_payslip = models.Constraint(
        'UNIQUE(backend_id, dossier, period, employee_number, employment_id)',
        'A payslip already exists for this employee and period.',
    )

    @api.depends('gross', 'employer_contributions', 'extra_cost')
    def _compute_total_cost(self) -> None:
        for slip in self:
            slip.total_cost = slip.gross + slip.employer_contributions + slip.extra_cost

    @api.depends('allocation_ids.percentage', 'allocation_ids.worksite')
    def _compute_allocated_pct(self) -> None:
        for slip in self:
            slip.allocated_pct = sum(
                slip.allocation_ids.filtered(lambda a: a.worksite != UNALLOCATED).mapped('percentage')
            )


class SilaePayslipAllocation(models.Model):
    """Share of a payslip allocated to one worksite (Silae analytic sub-category)."""
    _name = 'silae.payslip.allocation'
    _description = 'Silae payslip worksite allocation'
    _order = 'payslip_id, percentage desc'
    _rec_name = 'worksite'

    payslip_id = fields.Many2one('silae.payslip', required=True, ondelete='cascade', index=True)
    axis: str = fields.Char(help="Silae analytic category (e.g. Chantier).")
    worksite: str = fields.Char(required=True, index=True, help="Silae analytic sub-category.")
    percentage: float = fields.Float(digits=(5, 2))

    period = fields.Date(related='payslip_id.period', store=True, index=True)
    dossier: str = fields.Char(related='payslip_id.dossier', store=True)
    employee_name: str = fields.Char(related='payslip_id.employee_name', store=True, string='Employee')
    cost_amount: float = fields.Float(
        string='Employer cost', digits=(16, 2), compute='_compute_amounts', store=True,
    )
    net_amount: float = fields.Float(
        string='Net paid', digits=(16, 2), compute='_compute_amounts', store=True,
    )

    @api.depends('percentage', 'payslip_id.total_cost', 'payslip_id.net_paid')
    def _compute_amounts(self) -> None:
        for line in self:
            ratio = line.percentage / 100.0
            line.cost_amount = line.payslip_id.total_cost * ratio
            line.net_amount = line.payslip_id.net_paid * ratio
