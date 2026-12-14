"""Payroll retrieval from Silae: salaries paid and their analytic (worksite) split.

Plain Python, no ORM: fetches and normalises; the Odoo model only stores.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .silae_client import SilaeApiError, SilaeClient

EP_EMPLOYEES = '/v1/InfosSalaries/ListeSalaries'
EP_PAYSLIP_HEADER = '/v1/InfosBulletins/SalarieBulletinEntete'
EP_ALLOCATIONS = '/v1/AxesAnalytiques/LectureAxesAnalytiquesSalaries'
EP_PAYSLIP_LINES = '/v1/InfosBulletins/SalarieBulletinLignes'
EP_COUNTERS = '/v1/InfosBulletins/SalariesStockVar'
EP_VARIABLES = '/v1/VariablesASaisir/ListeVariablesASaisir'


@dataclass
class PayslipData:
    employee_number: str
    employee_name: str
    employment_id: int
    job_title: str
    gross: float
    net_paid: float
    employer_contributions: float
    extra_cost: float
    allocations: list[dict[str, Any]] = field(default_factory=list)  # {axis, worksite, percentage}
    lines: list[dict[str, Any]] = field(default_factory=list)        # payslip lines (all rubrics)
    counters: list[dict[str, Any]] = field(default_factory=list)     # {code, value}
    raw: str = ''


@dataclass
class PayrollImportResult:
    payslips: list[PayslipData] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def silae_period(period: date) -> str:
    """Silae period = first day of the month, ISO date-time (format to confirm on real Silae)."""
    return period.replace(day=1).strftime('%Y-%m-%dT00:00:00')


def parse_allocations(axes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """matricule -> [{axis, worksite, percentage}] from LectureAxesAnalytiquesSalaries."""
    result: dict[str, list[dict[str, Any]]] = {}
    for employee in axes or []:
        lines: list[dict[str, Any]] = []
        for axis in employee.get('affectationAnalytique') or []:
            title = axis.get('titreCategorie') or ''
            split = axis.get('sousCategoriesEnPC') or []
            if split:
                lines += [
                    {'axis': title, 'worksite': s.get('sousCategorie') or '', 'percentage': float(s.get('pc') or 0)}
                    for s in split
                ]
            elif axis.get('sousCategorieParDefaut'):
                lines.append({'axis': title, 'worksite': axis['sousCategorieParDefaut'], 'percentage': 100.0})
        result[employee.get('matriculeSalarie') or ''] = lines
    return result


UNALLOCATED = 'Unallocated'


def with_unallocated(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add the remainder under 'Unallocated' so worksite totals always equal the payroll total."""
    remainder = round(100.0 - sum(line['percentage'] for line in lines), 2)
    if remainder > 0:
        return [*lines, {'axis': '', 'worksite': UNALLOCATED, 'percentage': remainder}]
    return lines


def _num(value: Any) -> float:
    return float(value or 0)


def parse_lines(data: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Payslip lines (SalarieBulletinLignes): every rubric of the computed payslip, as is."""
    lines = []
    for seq, line in enumerate((data or {}).get('lignesBulletin') or [], start=1):
        lines.append({
            'sequence': seq,
            'code': line.get('codeLibelle') or '',
            'label': line.get('libelle') or '',
            'base_employee': _num(line.get('baseSalariale')),
            'rate_employee': _num(line.get('tauxOuMontantSalarial')),
            'amount_employee': _num(line.get('resultatSalarial')),
            'base_employer': _num(line.get('basePatronale')),
            'rate_employer': _num(line.get('tauxOuMontantPatronal')),
            'amount_employer': _num(line.get('resultatPatronal')),
            'ducs_code': line.get('codeDucs') or '',
            'mark_1': line.get('marque1') or '',
            'mark_2': line.get('marque2') or '',
            'date_from': parse_date(line.get('periodeDebut')),
            'date_to': parse_date(line.get('periodeFin')),
        })
    return lines


def parse_counters(data: dict[str, Any] | None, employee_number: str) -> list[dict[str, Any]]:
    """Counters (SalariesStockVar): parallel arrays of codes and values per employee."""
    for item in (data or {}).get('salariesStockVar') or []:
        if item.get('matriculeSalarie') in (None, '', employee_number):
            codes = item.get('codesStockVar') or []
            values = item.get('valeursStockVar') or []
            return [{'code': c, 'value': _num(v)} for c, v in zip(codes, values)]
    return []


def parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value[:10]) if value else None


def fetch_variable_catalogue(client: SilaeClient, dossier: str) -> list[dict[str, Any]]:
    """Variables configured on the dossier (ListeVariablesASaisir)."""
    data = client.call(EP_VARIABLES, {'numeroDossier': dossier}) or {}
    return [{
        'name': v.get('nom') or '',
        'family': v.get('famille') or '',
        'label': v.get('libelle_Long') or v.get('libelle_Court') or '',
        'short_label': v.get('libelle_Court') or '',
        'variable_type': int(v.get('type_Variable') or 0),
        'value_format': v.get('format') or '',
        'options': v.get('options') or '',
        'hidden': bool(v.get('masquee')),
    } for v in data.get('listeVariablesASaisir') or [] if v.get('nom')]


def _is_blocking(exc: SilaeApiError) -> bool:
    return exc.is_configuration_error or exc.status_code in (401, 403) or exc.status_code >= 500


def fetch_payroll(client: SilaeClient, dossier: str, period: date,
                  counter_codes: list[str] | None = None) -> PayrollImportResult:
    """Salaries paid for one dossier and one month: header, lines, counters, worksite allocation.

    Per employee: one call for the header, one for the lines, one for the counters (if codes given).
    A business error on one employee is collected; configuration/auth/network errors propagate.
    """
    p = silae_period(period)
    result = PayrollImportResult()

    employees = (client.call(EP_EMPLOYEES, {
        'numeroDossier': dossier,
        'listeSalariesOptions': {'optionActifSurPeriode': p},
    }) or {}).get('listeSalariesInformations') or []

    allocations = parse_allocations((client.call(EP_ALLOCATIONS, {
        'numeroDossier': dossier,
        'periode': p,
    }) or {}).get('axesAnalytiqueSalarie') or [])

    for employee in employees:
        number = employee.get('matriculeSalarie')
        if not number:
            continue
        try:
            head = client.call(EP_PAYSLIP_HEADER, {
                'numeroDossier': dossier,
                'requeteSalarieBulletinEntete': {'matriculeSalarie': number, 'periode': p},
            })
        except SilaeApiError as exc:
            if _is_blocking(exc):
                raise
            result.errors.append(f"{number} {employee.get('nomAffiche') or ''}: {exc}")
            continue
        if not head:
            continue  # no payslip this month

        lines: list[dict[str, Any]] = []
        counters: list[dict[str, Any]] = []
        try:
            lines = parse_lines(client.call(EP_PAYSLIP_LINES, {
                'numeroDossier': dossier,
                'requeteSalarieBulletinLignes': {
                    'matriculeSalarie': number,
                    'identifiantEmploi': head.get('identifiantEmploi') or 0,
                    'periode': p,
                    'indicePeriode': head.get('indicePeriode') or 0,
                },
            }))
            if counter_codes:
                counters = parse_counters(client.call(EP_COUNTERS, {
                    'numeroDossier': dossier,
                    'requeteSalariesStockVar': {
                        'matriculeSalarie': number, 'periodeDebut': p, 'periodeFin': p,
                        'codesStockVar': counter_codes,
                    },
                }), number)
        except SilaeApiError as exc:
            if _is_blocking(exc):
                raise
            result.errors.append(f"{number} {employee.get('nomAffiche') or ''} (lines/counters): {exc}")
        result.payslips.append(PayslipData(
            employee_number=number,
            employee_name=employee.get('nomAffiche') or '',
            employment_id=int(head.get('identifiantEmploi') or 0),
            job_title=head.get('intituleEmploi') or '',
            gross=float(head.get('brut') or 0),
            net_paid=float(head.get('netAPayer') or 0),
            employer_contributions=float(head.get('cumulRetenuesP') or 0),
            extra_cost=float(head.get('supplementCoutGlobal') or 0),
            allocations=with_unallocated(allocations.get(number, [])),
            lines=lines,
            counters=counters,
            raw=json.dumps(head, ensure_ascii=False, indent=1),
        ))
    return result
