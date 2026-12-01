"""Ca xoay — một nhân viên xoay giữa nhiều ca, ca thật của ngày do lượt chấm quyết định.

plans/plan-ca-xoay-hr.md. Phòng HR có Ca 1 (8h30-16h30) và Ca 2 (13h-21h) chồng nhau
13h-16h30. Thay vì sinh 2 lịch ca/ngày (cửa sổ gom lượt chấm chồng nhau → 1 lượt chấm
tính cho cả 2 ca), nhân viên được phân vào MỘT Shift Type "nhóm" (``vn_rotation_members``
liệt kê các ca thành viên). Mỗi ngày vẫn đúng 1 ``VN Employee Shift Instance``
(``vn_rotation_group`` = nhóm), và :func:`apply_rotation` đổi nó sang ca thành viên:

1. Chưa có lượt VÀO → giữ ca nhóm (ngày vắng tính như cũ).
2. Có lượt VÀO, chưa có lượt RA → ca TẠM theo giờ vào (mốc tách ``vn_rotation_cutoff``,
   mặc định ca có giờ bắt đầu gần nhất) — để báo trễ / phiếu quên chấm ra đúng ca.
3. Có cả VÀO và RA → chốt ca có tổng (phút trễ + phút về sớm) nhỏ nhất; nếu khác ca tạm,
   hoặc hai ca chênh nhau dưới :data:`REVIEW_GAP_MINUTES`, bật cờ ``vn_rotation_review``.
4. HR Manager chốt tay (``vn_rotation_source`` = "HR chốt") → không tự đổi nữa.

Lượt RA luôn nằm cùng lịch ca với lượt VÀO (chỉ có 1 lịch ca/ngày) — chỉ nhãn ca của cả
phiên có thể được chỉnh lúc chấm ra.

Phần thuần (không cần frappe) nằm trên cùng để test không cần bench.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta

SOURCE_AUTO = "Tự động"
SOURCE_HR = "HR chốt"
SI_DOCTYPE = "VN Employee Shift Instance"

# Hai ca chênh nhau (trễ + về sớm) dưới ngưỡng này → không chắc chắn, gắn cờ cho HR xem.
REVIEW_GAP_MINUTES = 60
# Khoảng gom lượt chấm để nhận diện, quanh hợp các ca thành viên.
LOOKBACK = timedelta(hours=3)
LOOKAHEAD = timedelta(hours=6)

_IN = {"IN", "CLOCK IN"}
_OUT = {"OUT", "CLOCK OUT"}


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #
def parse_members(text) -> list[str]:
    """``vn_rotation_members`` (mỗi dòng / dấu phẩy một tên ca) → danh sách, bỏ trùng."""
    if not isinstance(text, str):
        return []
    out: list[str] = []
    for part in re.split(r"[\n,]", text):
        name = part.strip()
        if name and name not in out:
            out.append(name)
    return out


def parse_cutoff(value) -> time | None:
    """Time field (``timedelta`` từ DB, ``time``, hoặc "HH:MM[:SS]") → ``time``."""
    if value is None or value == "":
        return None
    if isinstance(value, time):
        return value
    if isinstance(value, timedelta):
        secs = int(value.total_seconds()) % 86400
        return time(secs // 3600, (secs % 3600) // 60, secs % 60)
    m = re.match(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?", str(value))
    if not m:
        return None
    return time(int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def _as_dt(v) -> datetime | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None) if v.tzinfo else v
    try:
        return datetime.strptime(str(v)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            return datetime.fromisoformat(str(v)[:19])
        except ValueError:
            return None


def pick_by_checkin(members: list[dict], first_in, cutoff: time | None = None) -> str | None:
    """Ca TẠM theo giờ vào. ``members``: ``[{"name", "start", "end"}]`` (datetime wall).

    Có ``cutoff`` và đúng 2 ca: vào trước mốc → ca bắt đầu sớm hơn, từ mốc trở đi → ca
    muộn hơn. Còn lại: ca có giờ bắt đầu gần giờ vào nhất (hoà → ca sớm hơn).
    """
    t = _as_dt(first_in)
    if t is None or not members:
        return None
    ordered = sorted(members, key=lambda m: m["start"])
    if cutoff is not None and len(ordered) == 2:
        cut = datetime.combine(ordered[0]["start"].date(), cutoff)
        return ordered[0]["name"] if t < cut else ordered[1]["name"]
    return min(ordered, key=lambda m: abs(t - m["start"]))["name"]


def deviation_minutes(member: dict, first_in, last_out) -> float:
    """Phút trễ + phút về sớm nếu coi cặp vào–ra thuộc ``member``."""
    t_in, t_out = _as_dt(first_in), _as_dt(last_out)
    late = max(t_in - member["start"], timedelta(0))
    early = max(member["end"] - t_out, timedelta(0))
    return (late + early).total_seconds() / 60


def decide(
    members: list[dict],
    first_in,
    last_out=None,
    cutoff: time | None = None,
    review_gap: float = REVIEW_GAP_MINUTES,
) -> tuple[str | None, bool, str]:
    """Ca của ngày → ``(tên ca | None, cần HR xem, ghi chú)``.

    Không có lượt vào → ``(None, False, "")`` (giữ ca nhóm). Chỉ có lượt vào → ca tạm theo
    giờ vào. Có cả ra (sau vào) → ca có (trễ + về sớm) nhỏ nhất, hoà thì giữ ca tạm.
    """
    provisional = pick_by_checkin(members, first_in, cutoff)
    if provisional is None:
        return None, False, ""
    t_in, t_out = _as_dt(first_in), _as_dt(last_out)
    if t_out is None or t_out <= t_in:
        return provisional, False, ""
    scored = sorted(
        (deviation_minutes(m, t_in, t_out), 0 if m["name"] == provisional else 1, m["name"]) for m in members
    )
    best_dev, _, best = scored[0]
    hhmm = f"{t_in:%H:%M}–{t_out:%H:%M}"
    if best != provisional:
        return (
            best,
            True,
            f"Giờ vào gợi ý {provisional}, nhưng vào–ra {hhmm} khớp {best} hơn → tự chỉnh sang {best}.",
        )
    if len(scored) > 1 and scored[1][0] - best_dev < review_gap:
        return (
            best,
            True,
            f"Vào–ra {hhmm} gần khớp cả {best} và {scored[1][2]} — HR nên xem lại.",
        )
    return best, False, ""


def first_in_last_out(logs: list[dict]):
    """Lượt VÀO sớm nhất + lượt RA muộn nhất sau nó (``logs``: ``{"time", "log_type"}``)."""
    ins: list[datetime] = []
    outs: list[datetime] = []
    for lg in logs:
        t = _as_dt(lg.get("time"))
        kind = str(lg.get("log_type") or "").upper()
        if t is None:
            continue
        if kind in _IN:
            ins.append(t)
        elif kind in _OUT:
            outs.append(t)
    if not ins:
        return None, None
    first_in = min(ins)
    later_outs = [t for t in outs if t > first_in]
    return first_in, (max(later_outs) if later_outs else None)


# --------------------------------------------------------------------------- #
# Frappe-backed helpers
# --------------------------------------------------------------------------- #
def _frappe():
    import frappe

    return frappe


def _has_si_fields() -> bool:
    try:
        return bool(_frappe().get_meta(SI_DOCTYPE).has_field("vn_rotation_group"))
    except Exception:
        return False


def group_config(shift_type: str | None) -> dict | None:
    """``{"members": [...], "cutoff": time|None}`` nếu ``shift_type`` là nhóm ca xoay."""
    if not shift_type:
        return None
    frappe = _frappe()
    try:
        st = frappe.get_cached_doc("Shift Type", shift_type)
    except Exception:
        return None
    members = [m for m in parse_members(getattr(st, "vn_rotation_members", None)) if m != shift_type]
    if not members:
        return None
    return {"members": members, "cutoff": parse_cutoff(getattr(st, "vn_rotation_cutoff", None))}


def is_rotation_group(shift_type: str | None) -> bool:
    return group_config(shift_type) is not None


def member_windows(members: list[str], work_date) -> list[dict]:
    """Giờ dự kiến (wall, naive) của từng ca thành viên trong ngày ``work_date``."""
    from gege_hr.gege_hr.utils import tz as tz_utils

    frappe = _frappe()
    out = []
    for name in members:
        try:
            st = frappe.get_cached_doc("Shift Type", name)
        except Exception:
            continue
        if not (getattr(st, "start_time", None) and getattr(st, "end_time", None)):
            continue
        ps, pe = tz_utils.planned_window(work_date, st.start_time, st.end_time)
        out.append({"name": name, "start": tz_utils.wall(ps), "end": tz_utils.wall(pe)})
    return out


def hour_label(value) -> str:
    """``time`` / ``timedelta`` / "HH:MM[:SS]" → "8h30" / "13h" (nhãn ngắn trên lịch)."""
    t = parse_cutoff(value)
    if t is None:
        return ""
    return f"{t.hour}h{t.minute:02d}" if t.minute else f"{t.hour}h"


def pending_view(group: str) -> dict | None:
    """Ngày ca xoay CHƯA nhận diện (chưa chấm vào) → nhãn cho lịch.

    ``{"label": "Ca xoay HR (8h30 / 13h)", "options": [{shift_type, start_time, end_time}],
    "hours": 8.0}`` — lịch không hiện giờ bắt đầu của khung nhóm (8h30–21h) để nhân viên không
    hiểu nhầm là phải vào 8h30; ``hours`` = độ dài một ca thành viên (không phải 12,5h của khung).
    """
    cfg = group_config(group)
    if not cfg:
        return None
    frappe = _frappe()
    options, hours = [], 0.0
    for name in cfg["members"]:
        try:
            st = frappe.get_cached_doc("Shift Type", name)
        except Exception:
            continue
        if not (getattr(st, "start_time", None) and getattr(st, "end_time", None)):
            continue
        options.append({"shift_type": name, "start_time": str(st.start_time), "end_time": str(st.end_time)})
        if not hours:
            try:
                hours = float(getattr(st, "vn_shift_duration_hours", 0) or 0)
            except (TypeError, ValueError):
                hours = 0.0
    if not options:
        return None
    starts = " / ".join(hour_label(o["start_time"]) for o in options)
    return {"label": f"{group} ({starts})", "options": options, "hours": hours}


def provisional_shift(group: str, work_date, at) -> str | None:
    """Ca tạm của nhóm ``group`` nếu chấm vào lúc ``at`` (cho màn chấm công)."""
    cfg = group_config(group)
    if not cfg:
        return None
    return pick_by_checkin(member_windows(cfg["members"], work_date), at, cfg["cutoff"])


def _day_logs(employee: str, members: list[dict]) -> list[dict]:
    """Lượt chấm của nhân viên quanh hợp các ca thành viên trong ngày."""
    lo = min(m["start"] for m in members) - LOOKBACK
    hi = max(m["end"] for m in members) + LOOKAHEAD
    return (
        _frappe().db.get_all(
            "Employee Checkin",
            filters=[
                ["employee", "=", employee],
                ["time", ">=", lo.strftime("%Y-%m-%d %H:%M:%S")],
                ["time", "<=", hi.strftime("%Y-%m-%d %H:%M:%S")],
            ],
            fields=["time", "log_type"],
            order_by="time asc",
        )
        or []
    )


def shift_if_out_at(employee: str, group: str, work_date, out_at) -> str | None:
    """Ca sẽ được chốt nếu nhân viên chấm RA lúc ``out_at`` (để màn chấm công báo
    về sớm / bắt giải trình theo đúng ca cuối cùng, không theo ca tạm)."""
    cfg = group_config(group)
    if not cfg:
        return None
    members = member_windows(cfg["members"], work_date)
    if not members:
        return None
    first_in, _ = first_in_last_out(_day_logs(employee, members))
    if first_in is None:
        return None
    return decide(members, first_in, _as_dt(out_at), cfg["cutoff"])[0]


def _rebind_values(work_date, shift_type: str) -> dict:
    from gege_hr.gege_hr.doctype.vn_employee_shift_instance.vn_employee_shift_instance import derived_times

    vals = derived_times(work_date, shift_type)
    vals.update({"shift_type": shift_type, "shift_name": shift_type})
    return vals


def apply_rotation(shift_instance: str) -> dict | None:
    """Đổi lịch ca ngày (thuộc nhóm ca xoay) sang đúng ca theo lượt chấm hiện có.

    Gọi ở đầu ``calc.persist_work_session`` → mọi đường chấm (app, máy công ty, admin nhập,
    tính lại) đều đi qua. Idempotent; trả các giá trị đã ghi, hoặc ``None`` khi không đổi.
    """
    if not shift_instance or not _has_si_fields():
        return None
    frappe = _frappe()
    row = frappe.db.get_value(
        SI_DOCTYPE,
        shift_instance,
        [
            "name",
            "employee",
            "work_date",
            "shift_type",
            "docstatus",
            "vn_rotation_group",
            "vn_rotation_source",
            "vn_rotation_review",
            "vn_rotation_note",
        ],
        as_dict=True,
    )
    if not row or not row.vn_rotation_group or int(row.docstatus or 0) != 1:
        return None
    if row.vn_rotation_source == SOURCE_HR:
        return None
    cfg = group_config(row.vn_rotation_group)
    if not cfg:
        return None
    members = member_windows(cfg["members"], row.work_date)
    if not members:
        return None

    first_in, last_out = first_in_last_out(_day_logs(row.employee, members))
    chosen, review, note = decide(members, first_in, last_out, cfg["cutoff"])
    target = chosen or row.vn_rotation_group
    source = SOURCE_AUTO if chosen else ""
    if (
        row.shift_type == target
        and (row.vn_rotation_source or "") == source
        and int(row.vn_rotation_review or 0) == int(review)
        and (row.vn_rotation_note or "") == note
    ):
        return None
    vals = _rebind_values(row.work_date, target)
    vals.update({"vn_rotation_source": source, "vn_rotation_review": int(review), "vn_rotation_note": note})
    frappe.db.set_value(SI_DOCTYPE, shift_instance, vals)
    return vals


def set_by_hr(shift_instance: str, shift_type: str | None) -> dict:
    """HR Manager chốt ca của ngày (``shift_type`` thuộc nhóm) hoặc trả về tự nhận
    (``shift_type`` rỗng). Không tự gọi tính lại phiên công — người gọi làm."""
    frappe = _frappe()
    row = frappe.db.get_value(
        SI_DOCTYPE, shift_instance, ["name", "work_date", "vn_rotation_group", "docstatus"], as_dict=True
    )
    if not row or not row.vn_rotation_group or int(row.docstatus or 0) != 1:
        frappe.throw(frappe._("Ngày này không thuộc ca xoay."), frappe.ValidationError)
    if not shift_type:
        frappe.db.set_value(
            SI_DOCTYPE,
            shift_instance,
            {"vn_rotation_source": "", "vn_rotation_review": 0, "vn_rotation_note": ""},
        )
        return apply_rotation(shift_instance) or {}
    cfg = group_config(row.vn_rotation_group) or {"members": []}
    if shift_type not in cfg["members"]:
        frappe.throw(
            frappe._("{0} không thuộc nhóm {1}.").format(shift_type, row.vn_rotation_group),
            frappe.ValidationError,
        )
    vals = _rebind_values(row.work_date, shift_type)
    vals.update({"vn_rotation_source": SOURCE_HR, "vn_rotation_review": 0, "vn_rotation_note": ""})
    frappe.db.set_value(SI_DOCTYPE, shift_instance, vals)
    return vals


def rotation_view(si: dict | None) -> dict | None:
    """Khối ``rotation`` cho FE (drawer ngày / bảng công) từ 1 dòng lịch ca ngày."""
    if not si or not si.get("vn_rotation_group"):
        return None
    cfg = group_config(si.get("vn_rotation_group")) or {"members": []}
    current = si.get("shift_type")
    return {
        "group": si.get("vn_rotation_group"),
        "members": cfg["members"],
        "current": current if current in cfg["members"] else None,
        "source": si.get("vn_rotation_source") or "",
        "review": bool(int(si.get("vn_rotation_review") or 0)),
        "note": si.get("vn_rotation_note") or "",
    }
