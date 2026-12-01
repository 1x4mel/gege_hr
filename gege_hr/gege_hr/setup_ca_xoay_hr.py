"""Thiết lập ca xoay phòng HR (plans/plan-ca-xoay-hr.md) — chạy tay bằng ``bench execute``.

1. Tạo 3 Shift Type (idempotent — đã có thì chỉ điền chỗ trống, không ghi đè):
       bench --site erp-hr.local execute gege_hr.gege_hr.setup_ca_xoay_hr.ensure_shift_types

2. Chuyển nhân viên sang "Ca xoay HR" từ một ngày (mặc định CHẠY THỬ, không ghi gì):
       bench --site erp-hr.local execute gege_hr.gege_hr.setup_ca_xoay_hr.move_employees \\
           --kwargs "{'employees': ['HR-EMP-00078'], 'from_date': '2026-12-03'}"
   thêm ``'apply': 1`` để ghi thật. Phân ca cũ đang phủ ngày đó được cắt ``end_date``
   = from_date - 1 (Inactive nếu bắt đầu từ from_date trở đi); lịch ca ngày + phiên công
   của ca cũ từ from_date bị huỷ; lịch ca ngày ca xoay được sinh lại + tính phiên công.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, getdate

GROUP = "Ca xoay HR"
CA1 = "Ca HR 1 (8h30-16h30)"
CA2 = "Ca HR 2 (13h-21h)"
TEMPLATE = "Ca 9h-17h"  # ân hạn / cách tính công giống ca hành chính (owner chốt 01/12/2026)
CUTOFF = "10:45:00"

_COPY_FIELDS = [
    "vn_earliest_checkin_minutes",
    "vn_latest_checkin_minutes",
    "vn_earliest_checkout_minutes",
    "vn_latest_checkout_minutes",
    "vn_max_checkout_after_end_minutes",
    "vn_allow_overtime_after_shift",
    "vn_allow_overtime_before_shift",
    "vn_max_overtime_hours",
    "vn_max_total_work_hours",
    "vn_payable_day_method",
    "determine_check_in_and_check_out",
    "working_hours_calculation_based_on",
    "begin_check_in_before_shift_start_time",
    "allow_check_out_after_shift_end_time",
]

_SPECS = [
    {"name": CA1, "start_time": "08:30:00", "end_time": "16:30:00", "vn_shift_duration_hours": 8.0},
    {"name": CA2, "start_time": "13:00:00", "end_time": "21:00:00", "vn_shift_duration_hours": 8.0},
    {
        "name": GROUP,
        "start_time": "08:30:00",
        "end_time": "21:00:00",
        "vn_shift_duration_hours": 12.5,
        "vn_rotation_members": f"{CA1}\n{CA2}",
        "vn_rotation_cutoff": CUTOFF,
    },
]


def ensure_shift_types() -> dict:
    """Tạo Ca HR 1 / Ca HR 2 / Ca xoay HR nếu chưa có (copy thiết lập từ ``TEMPLATE``)."""
    tpl = frappe.get_doc("Shift Type", TEMPLATE)
    created, kept = [], []
    for spec in _SPECS:
        if frappe.db.exists("Shift Type", spec["name"]):
            kept.append(spec["name"])
            continue
        doc = frappe.new_doc("Shift Type")
        for f in _COPY_FIELDS:
            if tpl.get(f) not in (None, ""):
                doc.set(f, tpl.get(f))
        for k, v in spec.items():
            if k != "name":
                doc.set(k, v)
        doc.insert(set_name=spec["name"])
        created.append(spec["name"])
    frappe.db.commit()
    out = {"created": created, "kept": kept}
    print(out)
    return out


def _cancel_from(sa_name: str, employee: str, from_date) -> dict:
    sis = frappe.get_all(
        "VN Employee Shift Instance",
        filters={
            "employee": employee,
            "source_shift_assignment": sa_name,
            "work_date": [">=", from_date],
            "docstatus": 1,
        },
        pluck="name",
    )
    ws = (
        frappe.get_all(
            "VN Attendance Work Session",
            filters={"shift_instance": ["in", sis], "docstatus": ["<", 2]},
            pluck="name",
        )
        if sis
        else []
    )
    return {"si": sis, "ws": ws}


def move_employees(employees, from_date: str, apply: int = 0) -> dict:
    """Chuyển ``employees`` sang ``GROUP`` từ ``from_date``. ``apply=0`` = chạy thử."""
    from gege_hr.gege_hr.api.shift import _materialise_shift_instances
    from gege_hr.gege_hr.utils import calc

    if isinstance(employees, str):
        employees = frappe.parse_json(employees) if employees.startswith("[") else [employees]
    start = getdate(from_date)
    if not frappe.db.exists("Shift Type", GROUP):
        frappe.throw(f"Chưa có Shift Type {GROUP} — chạy ensure_shift_types trước.")
    report = {}
    for emp in employees:
        actions = {"cut": [], "inactive": [], "cancel_si": [], "cancel_ws": [], "new_sa": None, "errors": []}
        covering = [
            r
            for r in frappe.get_all(
                "Shift Assignment",
                filters={"employee": emp, "status": "Active", "docstatus": 1},
                fields=["name", "shift_type", "start_date", "end_date", "company"],
            )
            if not r.end_date or getdate(r.end_date) >= start
        ]
        if any(r.shift_type == GROUP for r in covering):
            actions["errors"].append("đã có phân ca Ca xoay HR — bỏ qua")
            report[emp] = actions
            continue
        for r in covering:
            dead = _cancel_from(r.name, emp, start)
            actions["cancel_si"] += dead["si"]
            actions["cancel_ws"] += dead["ws"]
            if getdate(r.start_date) >= start:
                actions["inactive"].append(r.name)
            else:
                actions["cut"].append(r.name)
            if apply:
                for w in dead["ws"]:
                    frappe.db.set_value(
                        "VN Attendance Work Session", w, "docstatus", 2, update_modified=False
                    )
                for s in dead["si"]:
                    d = frappe.get_doc("VN Employee Shift Instance", s)
                    d.flags.ignore_permissions = True
                    d.cancel()
                sa = frappe.get_doc("Shift Assignment", r.name)
                if getdate(r.start_date) >= start:
                    sa.db_set("status", "Inactive")
                else:
                    sa.db_set("end_date", add_days(start, -1))
        if apply:
            company = (covering[0].company if covering else None) or frappe.db.get_value(
                "Employee", emp, "company"
            )
            new = frappe.get_doc(
                {
                    "doctype": "Shift Assignment",
                    "employee": emp,
                    "shift_type": GROUP,
                    "company": company,
                    "start_date": start,
                    "status": "Active",
                }
            )
            new.flags.ignore_permissions = True
            new.insert()
            new.submit()
            actions["new_sa"] = new.name
            frappe.db.commit()
            _materialise_shift_instances(from_date=start, to_date=add_days(getdate(), 14), employee=emp)
            frappe.db.commit()
            for s in frappe.get_all(
                "VN Employee Shift Instance",
                filters={
                    "employee": emp,
                    "work_date": [">=", start],
                    "docstatus": 1,
                    "vn_rotation_group": GROUP,
                },
                pluck="name",
            ):
                try:
                    calc.persist_work_session(s, calculate_mode="batch")
                    frappe.db.commit()
                except Exception as ex:
                    frappe.db.rollback()
                    actions["errors"].append(f"{s}: {ex!r}"[:200])
        report[emp] = actions
    print(frappe.as_json({"apply": int(apply), "from_date": str(start), "report": report}))
    return report
