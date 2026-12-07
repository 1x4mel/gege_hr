"""
Naming utilities — auto-naming for transaction DocTypes.

Format: ``PREFIX-YYMMDD-XXXXXX`` (plan v5 §5.2), generated in ``before_insert``.
"""

from __future__ import annotations

import re
from datetime import datetime

try:
    import frappe  # type: ignore
except Exception:  # pragma: no cover
    frappe = None

# DocType → prefix map (plan v5 §5.2).
PREFIXES = {
    "VN Employee Shift Instance": "SI",
    "VN Attendance Raw Log": "RL",
    "VN Mobile Checkin Attempt": "MC",
    "VN Attendance Work Session": "WS",
    "VN Attendance Correction Request": "CR",
    "VN Overtime Request": "OR",
    "VN Monthly Attendance Period": "MAP",
    "VN Payroll Review Period": "PRP",
    "VN Salary Advance Request": "SAR",
    "VN Audit Event": "AE",
    "VN Attendance Calculation Run": "CRUN",
    "VN Attendance Exception": "EXC",
}


# Reverse of PREFIXES — the fallback counter must count the RIGHT doctype.
_PREFIX_TO_DOCTYPE = {v: k for k, v in PREFIXES.items()}


def _used_max(prefix: str, stamp: str) -> int:
    """Highest sequence already stored for ``PREFIX-YYMMDD-`` (0 if none).

    Names are zero-padded to 6 digits, so ``max(name)`` on the primary key is
    the numeric max for any realistic day.
    """
    doctype = _PREFIX_TO_DOCTYPE.get(prefix)
    if not doctype:
        return 0
    rows = frappe.db.sql(
        f"select max(name) from `tab{doctype}` where name like %s",
        (f"{prefix}-{stamp}-%",),
    )
    last = rows[0][0] if rows else None
    m = re.fullmatch(rf"{re.escape(prefix)}-{stamp}-(\d+)", str(last or ""))
    return int(m.group(1)) if m else 0


def _next_sequence(prefix: str, stamp: str) -> int:
    """6-digit counter from a Redis INCR per prefix+day, never behind the DB.

    The Redis cache is not persisted: a restart (the .116 reboot of
    07/12/2026 13:17) or a cache flush mid-day resets the counter to 1, and
    every insert then collides with the names created earlier that day
    (``VN Mobile Checkin Attempt MC-261207-000007 already exists`` — the
    employee cannot check in/out until enough failed attempts push the
    counter past the morning's last name). So after INCR, compare with the
    highest name already stored today and jump the counter past it.
    """
    key = f"gege_hr:seq:{prefix}:{stamp}"
    try:
        cache = frappe.cache()
        n = int(cache.incr(key))
    except Exception:
        # Redis unavailable: continue after the highest name already used
        # today for this prefix's own doctype.
        try:
            return _used_max(prefix, stamp) + 1
        except Exception:
            return 1
    try:
        used = _used_max(prefix, stamp)
    except Exception:
        return n
    if n <= used:
        # Atomic: concurrent callers may both jump — that only leaves gaps.
        n = int(cache.incrby(key, used - n + 1))
    return n


def set_yymmdd_name(doc, method: str | None = None) -> None:
    """Assign ``PREFIX-YYMMDD-XXXXXX`` to a transaction doc in before_insert.

    The DocType ``autoname`` is a date-less ``format:PREFIX-{#####}`` fallback.
    This hook ALWAYS overwrites it with the real date-stamped name — the old
    guard (``_is_new``, an attribute Frappe documents don't have) saw the
    autoname-assigned placeholder and returned, so every transaction row in
    production was literally named ``PREFIX-YYMMDD-12345`` (verified live:
    3650 WS / 3645 SI rows). Only a caller-provided *new-style* name wins.
    """
    if frappe is None or doc is None:
        return
    prefix = PREFIXES.get(doc.doctype)
    if not prefix:
        return
    existing = str(getattr(doc, "name", None) or "")
    if existing and not (existing.startswith("__") or re.fullmatch(rf"{re.escape(prefix)}-\d+", existing)):
        return  # explicit caller-provided name — respect it
    # Empty, temp, or the date-less autoname fallback → stamp the real name.
    stamp = datetime.utcnow().strftime("%y%m%d")
    seq = _next_sequence(prefix, stamp)
    doc.name = f"{prefix}-{stamp}-{seq:06d}"


def generate_unique_id(prefix: str) -> str:
    """Public helper to mint an id outside the doc hook context."""
    stamp = datetime.utcnow().strftime("%y%m%d")
    seq = _next_sequence(prefix, stamp)
    return f"{prefix}-{stamp}-{seq:06d}"
