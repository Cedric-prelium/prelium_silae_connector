from __future__ import annotations

from datetime import date
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from ..services.absences import AbsenceKey

MODULE = 'odoo.addons.silae_connector.models.hr_leave'


class FakeSilae:
    """In-memory Silae: the absences of one employee, as a set of keys."""

    def __init__(self, initial: set[AbsenceKey] | None = None) -> None:
        self.absences: set[AbsenceKey] = set(initial or ())
        self.calls: list[str] = []

    def read(self, client, dossier, number, date_from, date_to):
        return [k for k in self.absences if k.date_from <= date_to and k.date_to >= date_from]

    def add(self, client, dossier, number, key, comment=''):
        self.calls.append('add')
        self.absences.add(key)

    def modify(self, client, dossier, number, old, new, comment=''):
        self.calls.append('modify')
        self.absences.discard(old)
        self.absences.add(new)

    def delete(self, client, dossier, number, key):
        self.calls.append('delete')
        self.absences.discard(key)

    def patches(self):
        return [
            patch(f'{MODULE}.read_absences', side_effect=self.read),
            patch(f'{MODULE}.add_absence', side_effect=self.add),
            patch(f'{MODULE}.modify_absence', side_effect=self.modify),
            patch(f'{MODULE}.delete_absence', side_effect=self.delete),
        ]


@tagged('post_install', '-at_install', 'silae')
class TestSilaeLeave(TransactionCase):

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        backend = cls.env['silae.backend'].create({'name': 'Test', 'client_id': 'x',
                                                   'client_secret': 'x', 'subscription_key': 'x'})
        cls.env.company.write({'silae_backend_id': backend.id, 'silae_dossier': 'BIG01'})
        cls.employee = cls.env['hr.employee'].create({'name': 'Dupont', 'silae_employee_number': '0001'})
        cls.leave_type = cls.env['hr.leave.type'].create({
            'name': 'Silae test type',
            'requires_allocation': False,
            'leave_validation_type': 'no_validation',
            'request_unit': 'day',
        })
        cls.env['silae.leave.code'].create({'dossier': 'BIG01', 'leave_type_id': cls.leave_type.id, 'code': 'CP'})

    def setUp(self) -> None:
        super().setUp()
        self.silae = FakeSilae()
        for p in self.silae.patches():
            p.start()
            self.addCleanup(p.stop)

    def _leave(self, start: date, end: date):
        return self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'holiday_status_id': self.leave_type.id,
            'request_date_from': start,
            'request_date_to': end,
        })

    # --- Odoo -> Silae -------------------------------------------------------
    def test_validated_leave_is_queued_then_added(self) -> None:
        leave = self._leave(date(2026, 12, 22), date(2026, 12, 24))
        self.assertEqual(leave.state, 'validate')
        self.assertEqual(leave.silae_state, 'to_sync')
        leave._silae_push()
        self.assertEqual(leave.silae_state, 'synced')
        self.assertEqual(self.silae.absences, {AbsenceKey(date(2026, 12, 22), date(2026, 12, 24), 'CP')})

    def test_date_change_modifies(self) -> None:
        leave = self._leave(date(2026, 12, 22), date(2026, 12, 24))
        leave._silae_push()
        # Odoo forbids editing a validated time off from the UI (back to approval first);
        # its own code uses this context, e.g. when splitting a leave on a public holiday.
        leave.with_context(leave_skip_state_check=True).write({'request_date_to': date(2026, 12, 23)})
        self.assertEqual(leave.silae_state, 'to_sync')
        leave._silae_push()
        self.assertEqual(self.silae.calls, ['add', 'modify'])
        self.assertEqual(self.silae.absences, {AbsenceKey(date(2026, 12, 22), date(2026, 12, 23), 'CP')})

    def test_refused_leave_is_deleted(self) -> None:
        leave = self._leave(date(2026, 12, 22), date(2026, 12, 24))
        leave._silae_push()
        leave.action_refuse()
        leave._silae_push()
        self.assertEqual(self.silae.absences, set())
        self.assertFalse(leave.silae_sent_code)

    def test_push_is_idempotent(self) -> None:
        key = AbsenceKey(date(2026, 12, 22), date(2026, 12, 24), 'CP')
        self.silae.absences.add(key)  # already in Silae (e.g. previous run interrupted)
        leave = self._leave(key.date_from, key.date_to)
        leave._silae_push()
        self.assertEqual(self.silae.calls, [], "No duplicate add")
        self.assertEqual(leave.silae_state, 'synced')

    def test_missing_code_is_an_error(self) -> None:
        self.env['silae.leave.code'].search([]).unlink()
        leave = self._leave(date(2026, 12, 22), date(2026, 12, 24))
        leave._silae_push()
        self.assertEqual(leave.silae_state, 'error')
        self.assertIn('No Silae code', leave.silae_error)

    # --- Silae -> Odoo -------------------------------------------------------
    def test_pull_creates_validated_leave(self) -> None:
        key = AbsenceKey(date(2026, 12, 15), date(2026, 12, 15), 'CP')
        self.silae.absences.add(key)
        stats = self.env['hr.leave']._silae_pull(None, date(2026, 12, 1), date(2026, 12, 31))
        self.assertEqual(stats['created'], 1)
        leave = self.env['hr.leave'].search([('employee_id', '=', self.employee.id)])
        self.assertEqual((leave.state, leave.silae_origin, leave.silae_state), ('validate', 'silae', 'synced'))

    def test_pull_does_not_reimport_odoo_leave(self) -> None:
        leave = self._leave(date(2026, 12, 22), date(2026, 12, 24))
        leave._silae_push()
        stats = self.env['hr.leave']._silae_pull(None, date(2026, 12, 1), date(2026, 12, 31))
        self.assertEqual(stats['created'], 0, "No loop: the absence sent by Odoo is recognised")

    def test_pull_cancels_leave_removed_in_silae(self) -> None:
        key = AbsenceKey(date(2026, 12, 15), date(2026, 12, 15), 'CP')
        self.silae.absences.add(key)
        self.env['hr.leave']._silae_pull(None, date(2026, 12, 1), date(2026, 12, 31))
        self.silae.absences.clear()
        stats = self.env['hr.leave']._silae_pull(None, date(2026, 12, 1), date(2026, 12, 31))
        self.assertEqual(stats['cancelled'], 1)

    def test_pull_requeues_odoo_leave_removed_in_silae(self) -> None:
        leave = self._leave(date(2026, 12, 22), date(2026, 12, 24))
        leave._silae_push()
        self.silae.absences.clear()
        stats = self.env['hr.leave']._silae_pull(None, date(2026, 12, 1), date(2026, 12, 31))
        self.assertEqual(stats['requeued'], 1)
        self.assertEqual(leave.silae_state, 'to_sync', "Odoo is the reference for its own time off")

    def test_pull_unknown_code_reported(self) -> None:
        self.silae.absences.add(AbsenceKey(date(2026, 12, 21), date(2026, 12, 21), 'EVT'))
        stats = self.env['hr.leave']._silae_pull(None, date(2026, 12, 1), date(2026, 12, 31))
        self.assertEqual(stats['created'], 0)
        self.assertEqual(len(stats['errors']), 1)
