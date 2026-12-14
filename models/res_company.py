from __future__ import annotations

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    silae_backend_id = fields.Many2one('silae.backend', string='Silae backend')
    silae_dossier: str = fields.Char(
        string='Silae dossier',
        help="Silae dossier number (numeroDossier). Left empty on a branch: the parent company's is used.",
    )

    def _silae_config(self) -> tuple[models.Model, str]:
        """(backend, dossier) of this company, inherited from the parent company for branches."""
        self.ensure_one()
        company = self.sudo()
        while company:
            if company.silae_dossier and company.silae_backend_id:
                return company.silae_backend_id, company.silae_dossier
            company = company.parent_id
        return self.env['silae.backend'], ''
