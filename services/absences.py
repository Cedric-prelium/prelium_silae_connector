"""Silae absences transport: read, add, modify, delete.

Plain Python, no ORM. Silae returns no absence ID: an absence is identified by
its key (employee number, start date, end date, absence code).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .silae_client import SilaeClient

EP_READ = '/v1/Absences/SalarieAbsencesV2'
EP_ADD = '/v1/Absences/SalarieAjouterAbsenceV2'
EP_MODIFY = '/v1/Absences/SalarieModifierAbsenceV2'
EP_DELETE = '/v1/Absences/SalarieSupprimerAbsence'


@dataclass(frozen=True)
class AbsenceKey:
    """What identifies an absence in Silae (per dossier and employee)."""
    date_from: date
    date_to: date
    code: str


def silae_datetime(value: date) -> str:
    """Silae date-time format (to confirm on the real API)."""
    return value.strftime('%Y-%m-%dT00:00:00')


def parse_silae_date(value: str | None) -> date | None:
    if not value:
        return None
    return date.fromisoformat(value[:10])


def _key_fields(key: AbsenceKey) -> dict[str, Any]:
    return {
        'dateDebutAbsence': silae_datetime(key.date_from),
        'dateFinAbsence': silae_datetime(key.date_to),
        'codeAbsence': key.code,
    }


def read_absences(client: SilaeClient, dossier: str, employee_number: str,
                  date_from: date, date_to: date) -> list[AbsenceKey]:
    """Absences of one employee overlapping [date_from, date_to]."""
    data = client.call(EP_READ, {
        'numeroDossier': dossier,
        'requeteSalarieAbsences': {
            'matriculeSalarie': employee_number,
            'periodeDebut': silae_datetime(date_from),
            'periodeFin': silae_datetime(date_to),
        },
    }) or {}
    keys: list[AbsenceKey] = []
    for item in data.get('salarieAbsences') or []:
        start = parse_silae_date(item.get('dateDebutAbsence'))
        end = parse_silae_date(item.get('dateFinAbsence')) or start
        code = item.get('codeAbsence')
        if start and code:
            keys.append(AbsenceKey(start, end, code))
    return keys


def add_absence(client: SilaeClient, dossier: str, employee_number: str,
                key: AbsenceKey, comment: str = '') -> None:
    absence = _key_fields(key)
    if comment:
        absence['commentaire'] = comment[:250]
    client.call(EP_ADD, {
        'numeroDossier': dossier,
        'matriculeSalarie': employee_number,
        'absence': absence,
    })


def modify_absence(client: SilaeClient, dossier: str, employee_number: str,
                   old: AbsenceKey, new: AbsenceKey, comment: str = '') -> None:
    """The old key identifies the absence; absence_Modif carries the new values."""
    absence = _key_fields(new)
    if comment:
        absence['commentaire'] = comment[:250]
    client.call(EP_MODIFY, {
        'numeroDossier': dossier,
        'matriculeSalarie': employee_number,
        **_key_fields(old),
        'absence_Modif': absence,
    })


def delete_absence(client: SilaeClient, dossier: str, employee_number: str, key: AbsenceKey) -> None:
    client.call(EP_DELETE, {
        'numeroDossier': dossier,
        'matriculeSalarie': employee_number,
        **_key_fields(key),
    })
