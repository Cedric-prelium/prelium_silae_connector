from __future__ import annotations

from datetime import date

from odoo.tests import tagged
from odoo.tests.common import BaseCase

from ..services import SilaeApiError
from ..services.payroll import (
    EP_ALLOCATIONS, EP_COUNTERS, EP_EMPLOYEES, EP_PAYSLIP_HEADER, EP_PAYSLIP_LINES, EP_VARIABLES,
    fetch_payroll, fetch_variable_catalogue,
)


class FakeClient:
    """Answers by endpoint; records the payloads sent."""

    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.sent: list[tuple[str, dict]] = []

    def call(self, endpoint: str, payload: dict | None = None):
        self.sent.append((endpoint, payload))
        answer = self.answers.get(endpoint)
        if isinstance(answer, Exception):
            raise answer
        return answer


BASE_ANSWERS = {
    EP_EMPLOYEES: {'listeSalariesInformations': [{'matriculeSalarie': '0001', 'nomAffiche': 'DUPONT'}]},
    EP_ALLOCATIONS: {'axesAnalytiqueSalarie': []},
    EP_PAYSLIP_HEADER: {'identifiantEmploi': 1, 'brut': 3200, 'netAPayer': 2496, 'cumulRetenuesP': 1344},
    EP_PAYSLIP_LINES: {'lignesBulletin': [
        {'codeLibelle': '1000', 'libelle': 'Salaire de base', 'baseSalariale': 151.67,
         'tauxOuMontantSalarial': 19.45, 'resultatSalarial': 2950, 'periodeDebut': '2026-11-01T00:00:00'},
        {'codeLibelle': '2010', 'libelle': 'Prime de chantier', 'resultatSalarial': 250},
    ]},
    EP_COUNTERS: {'salariesStockVar': [
        {'matriculeSalarie': '0001', 'codesStockVar': ['CP_N1_SOLDE', 'RTT_SOLDE'], 'valeursStockVar': [12.5, 4]},
    ]},
}


@tagged('post_install', '-at_install', 'silae')
class TestSilaePayrollFetch(BaseCase):

    def test_lines_are_read(self) -> None:
        result = fetch_payroll(FakeClient(BASE_ANSWERS), 'BIG01', date(2026, 11, 15))
        lines = result.payslips[0].lines
        self.assertEqual([l['code'] for l in lines], ['1000', '2010'])
        self.assertEqual(lines[1]['amount_employee'], 250)
        self.assertEqual(lines[0]['date_from'], date(2026, 11, 1))

    def test_counters_only_when_codes_given(self) -> None:
        client = FakeClient(BASE_ANSWERS)
        result = fetch_payroll(client, 'BIG01', date(2026, 11, 1))
        self.assertEqual(result.payslips[0].counters, [])
        self.assertNotIn(EP_COUNTERS, [e for e, _ in client.sent])

        result = fetch_payroll(FakeClient(BASE_ANSWERS), 'BIG01', date(2026, 11, 1), ['CP_N1_SOLDE', 'RTT_SOLDE'])
        self.assertEqual(result.payslips[0].counters,
                         [{'code': 'CP_N1_SOLDE', 'value': 12.5}, {'code': 'RTT_SOLDE', 'value': 4.0}])

    def test_lines_error_keeps_payslip(self) -> None:
        answers = {**BASE_ANSWERS, EP_PAYSLIP_LINES: SilaeApiError(400, raw='no lines')}
        result = fetch_payroll(FakeClient(answers), 'BIG01', date(2026, 11, 1))
        self.assertEqual(len(result.payslips), 1, "Header kept even if lines fail")
        self.assertEqual(result.payslips[0].lines, [])
        self.assertEqual(len(result.errors), 1)

    def test_lines_server_error_propagates(self) -> None:
        answers = {**BASE_ANSWERS, EP_PAYSLIP_LINES: SilaeApiError(500, raw='down')}
        with self.assertRaises(SilaeApiError):
            fetch_payroll(FakeClient(answers), 'BIG01', date(2026, 11, 1))

    def test_variable_catalogue(self) -> None:
        client = FakeClient({EP_VARIABLES: {'listeVariablesASaisir': [
            {'nom': '2010', 'famille': 'Primes', 'libelle_Long': 'Prime de chantier', 'type_Variable': 1},
            {'nom': '', 'famille': 'Ignored'},
        ]}})
        variables = fetch_variable_catalogue(client, 'BIG01')
        self.assertEqual(len(variables), 1)
        self.assertEqual((variables[0]['name'], variables[0]['family']), ('2010', 'Primes'))
