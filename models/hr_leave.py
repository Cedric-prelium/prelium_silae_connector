"""Two-way time off synchronisation between Odoo (hr.leave) and Silae.

Rule: each time off follows its origin.
- Created in Odoo  -> Odoo is the reference: pushed to Silae (add / modify / delete).
- Created in Silae -> Silae is the reference: imported into Odoo, cancelled if removed in Silae.

Silae returns no absence ID: an absence is identified by (employee number, dates, code).
The last key sent to / read from Silae is stored on the leave (silae_sent_*): it is what
allows modifying or deleting the absence later, and recognising it when reading it back.
"""
from __future__ import annotations

import logging
from typing import Any

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..services import SilaeApiError, SilaeConnectionError, SilaeError
from ..services.absences import AbsenceKey, add_absence, delete_absence, modify_absence, read_absences

_logger = logging.getLogger(__name__)

SYNC_FIELDS = frozenset({
    'state', 'request_date_from', 'request_date_to', 'date_from', 'date_to', 'holiday_status_id', 'employee_id',
})
CTX_SYNC = 'silae_sync'   # set by the connector itself: do not re-queue its own writes
CTX_CRON = 'silae_cron'   # commit after each unit of work


class SilaeSyncError(Exception):
    """Missing configuration for one time off (dossier, employee number, absence code)."""


def _is_fatal(exc: SilaeError) -> bool:
    """Errors that will fail for every record: stop the batch instead of flagging each record."""
    if isinstance(exc, SilaeConnectionError):
        return True
    if isinstance(exc, SilaeApiError):
        return exc.is_configuration_error or exc.status_code in (401, 403) or exc.status_code >= 500
    return False


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    silae_origin: str = fields.Selection(
        [('odoo', 'Odoo'), ('silae', 'Silae')], string='Silae origin',
        default='odoo', required=True, copy=False, readonly=True,
    )
    silae_state: str = fields.Selection(
        [('none', 'Not sent'), ('to_sync', 'To sync'), ('synced', 'Synced'), ('error', 'Error')],
        string='Silae status', default='none', required=True, copy=False, readonly=True, index=True,
    )
    silae_error: str = fields.Text(string='Silae error', copy=False, readonly=True)
    silae_last_sync = fields.Datetime(string='Last Silae sync', copy=False, readonly=True)
    silae_sent_date_from = fields.Date(string='Silae start', copy=False, readonly=True)
    silae_sent_date_to = fields.Date(string='Silae end', copy=False, readonly=True)
    silae_sent_code: str = fields.Char(string='Silae code', copy=False, readonly=True)

    # ------------------------------------------------------------------ #
    # Hooks: queue Odoo-side changes
    # ------------------------------------------------------------------ #
    @api.model_create_multi
    def create(self, vals_list: list[dict[str, Any]]) -> 'HrLeave':
        leaves = super().create(vals_list)
        if not self.env.context.get(CTX_SYNC):
            leaves.filtered(lambda l: l.silae_origin == 'odoo' and l.state == 'validate')._silae_mark_to_sync()
        return leaves

    def write(self, vals: dict[str, Any]) -> bool:
        result = super().write(vals)
        if self.env.context.get(CTX_SYNC) or not SYNC_FIELDS & set(vals):
            return result
        from_odoo = self.filtered(lambda l: l.silae_origin == 'odoo' and (l.state == 'validate' or l.silae_sent_code))
        from_odoo._silae_mark_to_sync()
        from_silae = self.filtered(lambda l: l.silae_origin == 'silae')
        if from_silae:
            from_silae._silae_write({
                'silae_state': 'error',
                'silae_error': _("Changed in Odoo, but this time off comes from Silae: change it in Silae instead."),
            })
        return result

    def unlink(self) -> bool:
        if not self.env.context.get(CTX_SYNC):
            for leave in self.filtered(lambda l: l.silae_origin == 'odoo' and l.silae_sent_code):
                leave._silae_delete_now()
        return super().unlink()

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _silae_write(self, vals: dict[str, Any]) -> None:
        """Connector's own writes: sudo (time off rights) and no re-queue."""
        self.sudo().with_context(**{CTX_SYNC: True}).write(vals)

    def _silae_mark_to_sync(self) -> None:
        if self:
            self._silae_write({'silae_state': 'to_sync', 'silae_error': False})

    def _silae_target(self) -> tuple[models.Model, str, str]:
        """(backend, dossier, employee number) for this time off, or SilaeSyncError."""
        self.ensure_one()
        employee = self.employee_id.sudo()
        backend, dossier = employee.company_id._silae_config()
        if not dossier:
            raise SilaeSyncError(_("No Silae backend/dossier configured on company %s.", employee.company_id.name))
        if not employee.silae_employee_number:
            raise SilaeSyncError(_("Employee %s has no Silae employee number.", employee.name))
        return backend, dossier, employee.silae_employee_number

    def _silae_desired_key(self, dossier: str) -> AbsenceKey | None:
        """What Silae should hold for this time off: None if it should not exist there."""
        self.ensure_one()
        if self.state != 'validate':
            return None
        code = self.env['silae.leave.code'].sudo()._code_for(dossier, self.holiday_status_id)
        if not code:
            raise SilaeSyncError(_("No Silae code for time off type %(type)s in dossier %(dossier)s.",
                                   type=self.holiday_status_id.name, dossier=dossier))
        return AbsenceKey(self.request_date_from, self.request_date_to, code)

    def _silae_sent_key(self) -> AbsenceKey | None:
        self.ensure_one()
        if not self.silae_sent_code:
            return None
        return AbsenceKey(self.silae_sent_date_from, self.silae_sent_date_to, self.silae_sent_code)

    def _silae_sent_vals(self, key: AbsenceKey | None) -> dict[str, Any]:
        return {
            'silae_sent_date_from': key.date_from if key else False,
            'silae_sent_date_to': key.date_to if key else False,
            'silae_sent_code': key.code if key else False,
            'silae_last_sync': fields.Datetime.now(),
        }

    def _silae_commit(self) -> None:
        if self.env.context.get(CTX_CRON):
            self.env.cr.commit()  # keep what was already sent if a later record fails

    # ------------------------------------------------------------------ #
    # Odoo -> Silae
    # ------------------------------------------------------------------ #
    def _silae_push_one(self) -> None:
        """Make Silae match this time off. Idempotent: reads Silae first."""
        self.ensure_one()
        backend, dossier, number = self._silae_target()
        desired = self._silae_desired_key(dossier)
        sent = self._silae_sent_key()
        if not desired and not sent:
            self._silae_write({**self._silae_sent_vals(None), 'silae_state': 'none', 'silae_error': False})
            return

        client = backend._get_client()
        keys = [k for k in (desired, sent) if k]
        existing = set(read_absences(client, dossier, number,
                                     min(k.date_from for k in keys), max(k.date_to for k in keys)))
        comment = f"Odoo #{self.id}"

        if desired:
            if desired in existing:
                if sent and sent != desired and sent in existing:
                    delete_absence(client, dossier, number, sent)  # old version left behind
            elif sent and sent in existing:
                modify_absence(client, dossier, number, sent, desired, comment)
            else:
                add_absence(client, dossier, number, desired, comment)
        elif sent in existing:
            delete_absence(client, dossier, number, sent)

        self._silae_write({
            **self._silae_sent_vals(desired),
            'silae_state': 'synced' if desired else 'none',
            'silae_error': False,
        })

    def _silae_push(self) -> dict[str, int]:
        """Push Odoo-origin time off to Silae. Returns counts; raises UserError on fatal errors
        (except in cron, where the error is logged and the remaining records stay queued)."""
        stats = {'synced': 0, 'errors': 0}
        for leave in self.filtered(lambda l: l.silae_origin == 'odoo'):
            try:
                leave._silae_push_one()
                stats['synced'] += 1
            except SilaeSyncError as exc:
                leave._silae_write({'silae_state': 'error', 'silae_error': str(exc)})
                stats['errors'] += 1
            except SilaeError as exc:
                if _is_fatal(exc):
                    leave._silae_write({'silae_error': str(exc)})  # stays 'to_sync'
                    self._silae_commit()
                    if self.env.context.get(CTX_CRON):
                        _logger.error("Silae push stopped: %s", exc)
                        return stats
                    raise UserError(_("Silae synchronisation stopped: %s", exc)) from exc
                leave._silae_write({'silae_state': 'error', 'silae_error': str(exc)})
                stats['errors'] += 1
            self._silae_commit()
        return stats

    def _silae_delete_now(self) -> None:
        """Before deleting an Odoo time off already sent: remove it from Silae, or block the deletion."""
        self.ensure_one()
        try:
            backend, dossier, number = self._silae_target()
            sent = self._silae_sent_key()
            client = backend._get_client()
            if sent in set(read_absences(client, dossier, number, sent.date_from, sent.date_to)):
                delete_absence(client, dossier, number, sent)
        except (SilaeSyncError, SilaeError) as exc:
            raise UserError(_("%(leave)s could not be removed from Silae, so it was not deleted: %(error)s",
                              leave=self.display_name, error=exc)) from exc

    def action_silae_push(self) -> bool:
        self._silae_mark_to_sync()
        self._silae_push()
        return True

    # ------------------------------------------------------------------ #
    # Silae -> Odoo
    # ------------------------------------------------------------------ #
    @api.model
    def _silae_pull(self, companies: models.Model | None = None,
                    date_from: Any = None, date_to: Any = None) -> dict[str, Any]:
        """Read absences from Silae for every mapped employee and reconcile:
        - unknown in Odoo            -> create a validated time off (origin Silae)
        - Silae-origin, gone in Silae -> cancel it in Odoo
        - Odoo-origin, gone in Silae  -> queue it again (Odoo is the reference)
        """
        today = fields.Date.context_today(self)
        date_from = date_from or today.replace(day=1) - relativedelta(months=1)
        date_to = date_to or today.replace(day=1) + relativedelta(months=2, days=-1)

        domain = [('silae_employee_number', '!=', False)]
        if companies:
            domain.append(('company_id', 'child_of', companies.ids))
        employees = self.env['hr.employee'].sudo().search(domain)

        Leave = self.sudo().with_context(**{CTX_SYNC: True})
        Codes = self.env['silae.leave.code'].sudo()
        stats: dict[str, Any] = {'created': 0, 'cancelled': 0, 'requeued': 0, 'errors': []}

        for employee in employees:
            backend, dossier = employee.company_id._silae_config()
            if not dossier:
                continue
            try:
                in_silae = set(read_absences(backend._get_client(), dossier,
                                             employee.silae_employee_number, date_from, date_to))
            except SilaeError as exc:
                if _is_fatal(exc):
                    raise UserError(_("Silae import stopped: %s", exc)) from exc
                stats['errors'].append(f"{employee.name}: {exc}")
                continue

            known = Leave.search([
                ('employee_id', '=', employee.id),
                ('silae_sent_code', '!=', False),
                ('silae_sent_date_from', '<=', date_to),
                ('silae_sent_date_to', '>=', date_from),
            ])
            known_by_key = {leave._silae_sent_key(): leave for leave in known}

            for key in sorted(in_silae - set(known_by_key), key=lambda k: k.date_from):
                leave_type = Codes._type_for(dossier, key.code)
                label = f"{employee.name} {key.date_from}→{key.date_to} {key.code}"
                if not leave_type:
                    stats['errors'].append(_("%s: no Odoo time off type mapped to this Silae code.", label))
                    continue
                try:
                    with self.env.cr.savepoint():
                        leave = Leave.create({
                            'employee_id': employee.id,
                            'holiday_status_id': leave_type.id,
                            'request_date_from': key.date_from,
                            'request_date_to': key.date_to,
                            'private_name': _("Imported from Silae"),
                            'silae_origin': 'silae',
                            'silae_state': 'synced',
                            **self._silae_sent_vals(key),
                        })
                        if leave.state != 'validate':
                            leave._action_validate(check_state=False)
                    stats['created'] += 1
                except (UserError, ValidationError) as exc:
                    stats['errors'].append(f"{label}: {exc}")

            for key, leave in known_by_key.items():
                if key in in_silae or leave.state != 'validate':
                    continue
                if leave.silae_origin == 'silae':
                    leave._force_cancel(_("Removed in Silae."), notify_responsibles=False)
                    leave.write({**self._silae_sent_vals(None), 'silae_state': 'none', 'silae_error': False})
                    stats['cancelled'] += 1
                else:
                    leave.write({**self._silae_sent_vals(None), 'silae_state': 'to_sync', 'silae_error': False})
                    stats['requeued'] += 1

            self._silae_commit()
        return stats

    # ------------------------------------------------------------------ #
    # Crons
    # ------------------------------------------------------------------ #
    @api.model
    def _cron_silae_push(self) -> None:
        self.search([('silae_state', '=', 'to_sync'), ('silae_origin', '=', 'odoo')], limit=500) \
            .with_context(**{CTX_CRON: True})._silae_push()

    @api.model
    def _cron_silae_pull(self) -> None:
        stats = self.with_context(**{CTX_CRON: True})._silae_pull()
        if stats['errors']:
            _logger.warning("Silae absences import: %s", "; ".join(map(str, stats['errors'])))
