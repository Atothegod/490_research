"""Public, non-sequential references for incident cases."""

import secrets

from django.utils import timezone


_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def ensure_case_reference(incident):
    """Return a stable public case reference, assigning one when absent."""
    if incident.external_incident_id:
        return incident.external_incident_id
    suffix = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    incident.external_incident_id = f"CIT-{timezone.localdate():%Y%m%d}-{suffix}"
    incident.save(update_fields=["external_incident_id"])
    return incident.external_incident_id


def find_owned_case(cases, reference):
    """Find by public reference; accept a numeric primary key for old links."""
    reference = (reference or "").strip()
    if not reference:
        return None
    case = cases.filter(external_incident_id__iexact=reference).first()
    if case is None and reference.isascii() and reference.isdigit():
        case = cases.filter(pk=int(reference)).first()
    return case


def case_report_summary(incident):
    """Summarize the recorded report using public incident fields."""
    lines = [f"เคส {ensure_case_reference(incident)} แจ้งเรื่อง {incident.problem.strip()} ค่ะ"]
    if incident.location:
        lines.append(f"จุดเกิดเหตุ: {incident.location}")
    if incident.explicit_request:
        lines.append(f"ความช่วยเหลือที่ขอ: {incident.explicit_request}")
    return "\n".join(lines)
