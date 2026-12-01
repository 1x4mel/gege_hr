"""Bench-free tests for ``utils/shift_rotation.py`` — ca xoay HR (plans/plan-ca-xoay-hr.md).

Ca HR 1 = 08:30–16:30, Ca HR 2 = 13:00–21:00, mốc tách 10:45 (owner chốt 01/12/2026).
Bảng ví dụ trong plan là hợp đồng: giờ vào → ca tạm; cặp vào–ra → ca chốt + cờ "cần xem".
"""

from datetime import datetime, time, timedelta

import pytest

from gege_hr.gege_hr.utils.shift_rotation import (
    decide,
    deviation_minutes,
    first_in_last_out,
    hour_label,
    parse_cutoff,
    parse_members,
    pick_by_checkin,
)

DAY = "2026-12-02"
CA1, CA2 = "Ca HR 1", "Ca HR 2"
CUTOFF = time(10, 45)


def at(hhmm: str, day: str = DAY) -> datetime:
    return datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M")


MEMBERS = [
    {"name": CA1, "start": at("08:30"), "end": at("16:30")},
    {"name": CA2, "start": at("13:00"), "end": at("21:00")},
]


# --------------------------------------------------------------------------- #
# Cấu hình
# --------------------------------------------------------------------------- #
def test_parse_members_lines_commas_dedupe():
    assert parse_members(f"{CA1}\n {CA2} \n\n{CA1}") == [CA1, CA2]
    assert parse_members(f"{CA1}, {CA2}") == [CA1, CA2]
    assert parse_members("") == []
    assert parse_members(None) == []


def test_parse_members_ignores_non_string():
    # Test doubles (MagicMock) trả về object lạ — không được coi là nhóm ca xoay.
    assert parse_members(object()) == []


@pytest.mark.parametrize(
    "raw, want",
    [
        (timedelta(hours=10, minutes=45), time(10, 45)),
        ("10:45:00", time(10, 45)),
        ("10:45", time(10, 45)),
        (time(10, 45), time(10, 45)),
        (None, None),
        ("", None),
        ("abc", None),
    ],
)
def test_parse_cutoff(raw, want):
    assert parse_cutoff(raw) == want


# --------------------------------------------------------------------------- #
# Ca tạm theo giờ vào (mốc 10:45)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "hhmm, want",
    [
        ("07:40", CA1),
        ("08:20", CA1),
        ("08:45", CA1),
        ("10:30", CA1),
        ("10:44", CA1),
        ("10:45", CA2),  # từ mốc trở đi = ca muộn
        ("11:00", CA2),
        ("12:50", CA2),
        ("13:10", CA2),
    ],
)
def test_pick_by_checkin_cutoff(hhmm, want):
    assert pick_by_checkin(MEMBERS, at(hhmm), CUTOFF) == want


def test_pick_by_checkin_nearest_start_without_cutoff():
    # Không mốc → ca có giờ bắt đầu gần nhất; điểm giữa 10:45 hoà → ca sớm hơn.
    assert pick_by_checkin(MEMBERS, at("10:44"), None) == CA1
    assert pick_by_checkin(MEMBERS, at("10:45"), None) == CA1
    assert pick_by_checkin(MEMBERS, at("10:46"), None) == CA2


def test_pick_by_checkin_order_independent():
    assert pick_by_checkin(list(reversed(MEMBERS)), at("09:00"), CUTOFF) == CA1


def test_pick_by_checkin_no_input():
    assert pick_by_checkin(MEMBERS, None, CUTOFF) is None
    assert pick_by_checkin([], at("09:00"), CUTOFF) is None


def test_deviation_minutes():
    assert deviation_minutes(MEMBERS[0], at("11:00"), at("16:30")) == 150
    assert deviation_minutes(MEMBERS[1], at("11:00"), at("16:30")) == 270
    # Đến sớm / về muộn không bị tính là lệch.
    assert deviation_minutes(MEMBERS[1], at("11:00"), at("21:30")) == 0


# --------------------------------------------------------------------------- #
# Chốt theo cặp vào–ra
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "t_in, t_out, want, review",
    [
        ("08:40", "16:30", CA1, False),  # Ca 1 trễ 10'
        ("08:25", "17:30", CA1, False),  # Ca 1 ở lại muộn
        ("08:30", "21:00", CA1, True),  # phủ trọn cả hai ca → giữ ca tạm, gắn cờ HR xem (OT)
        ("13:05", "21:00", CA2, False),  # Ca 2 trễ 5'
        ("13:00", "20:30", CA2, False),  # Ca 2 về sớm 30'
        ("11:00", "21:00", CA2, False),  # Ca 2 đến sớm
        ("11:00", "16:30", CA1, True),  # Ca 1 đến trễ sau mốc → tự chỉnh về Ca 1, gắn cờ
        ("10:50", "16:30", CA1, True),
        ("12:00", "17:00", CA1, True),  # không rõ ca → chọn ít lệch hơn, gắn cờ
    ],
)
def test_decide_pair(t_in, t_out, want, review):
    got, flagged, note = decide(MEMBERS, at(t_in), at(t_out), CUTOFF)
    assert (got, flagged) == (want, review)
    assert bool(note) == review


def test_decide_in_only_is_provisional():
    assert decide(MEMBERS, at("11:00"), None, CUTOFF) == (CA2, False, "")
    assert decide(MEMBERS, at("08:31"), None, CUTOFF) == (CA1, False, "")


def test_decide_no_checkin_keeps_group():
    assert decide(MEMBERS, None, at("16:30"), CUTOFF) == (None, False, "")


def test_decide_out_before_in_ignored():
    assert decide(MEMBERS, at("13:00"), at("12:00"), CUTOFF) == (CA2, False, "")


def test_decide_note_mentions_switch():
    _, _, note = decide(MEMBERS, at("11:00"), at("16:30"), CUTOFF)
    assert CA1 in note and CA2 in note and "11:00–16:30" in note


def test_decide_close_call_flags_review():
    # Cùng ca tạm nhưng hai ca chênh dưới 60' → vẫn gắn cờ.
    got, flagged, note = decide(MEMBERS, at("10:40"), at("18:50"), CUTOFF)
    # Ca 1: trễ 130'; Ca 2: về sớm 130' → hoà → giữ ca tạm (Ca 1), gắn cờ.
    assert (got, flagged) == (CA1, True)
    assert "gần khớp" in note


# --------------------------------------------------------------------------- #
# Gom lượt chấm
# --------------------------------------------------------------------------- #
def log(hhmm: str, lt: str, day: str = DAY) -> dict:
    return {"time": f"{day} {hhmm}:00", "log_type": lt}


def test_first_in_last_out_basic():
    logs = [log("08:35", "IN"), log("12:00", "OUT"), log("13:00", "IN"), log("16:40", "OUT")]
    assert first_in_last_out(logs) == (at("08:35"), at("16:40"))


def test_first_in_last_out_ignores_out_before_first_in():
    # Lượt RA của ca hôm trước lọt vào khoảng gom (trước lượt VÀO đầu tiên) bị bỏ.
    logs = [log("06:00", "OUT"), log("13:02", "IN")]
    assert first_in_last_out(logs) == (at("13:02"), None)


def test_first_in_last_out_no_in():
    assert first_in_last_out([log("16:30", "OUT")]) == (None, None)
    assert first_in_last_out([]) == (None, None)


def test_first_in_last_out_accepts_datetime_and_clock_tokens():
    logs = [{"time": at("08:30"), "log_type": "Clock In"}, {"time": at("16:31"), "log_type": "clock out"}]
    assert first_in_last_out(logs) == (at("08:30"), at("16:31"))


@pytest.mark.parametrize(
    "raw, want",
    [
        (timedelta(hours=8, minutes=30), "8h30"),
        (timedelta(hours=13), "13h"),
        ("08:30:00", "8h30"),
        ("21:00", "21h"),
        (None, ""),
    ],
)
def test_hour_label(raw, want):
    assert hour_label(raw) == want
