# Ca xoay phòng HR — tự nhận diện ca theo lượt chấm

Owner duyệt 01/12/2026. Phòng HR có 2 ca chồng nhau:

| Ca | Giờ |
|---|---|
| Ca HR 1 (8h30-16h30) | 08:30 – 16:30 |
| Ca HR 2 (13h-21h) | 13:00 – 21:00 |

Nhân viên HR xoay ca liên tục. Khi chấm vào, hệ thống phải tự biết đang vào ca nào; lượt ra phải
về đúng ca của lượt vào.

## Quyết định của owner (01/12/2026)

1. Hướng C — "ca xoay tự nhận diện", ngày nào HR Manager chốt trước thì theo chốt.
2. Mốc tách theo giờ vào: **10:45**.
3. Áp cho Bình (HR-EMP-00078), Thuý An (HR-EMP-00076), Thiên Ân (HR-EMP-00075).
4. Chỉ **HR Manager** (và System Manager) được đổi ca đã tự nhận diện.
5. Ân hạn trễ / về sớm / cách tính công giống `Ca 9h-17h` (Theo phút).

## Vì sao không sinh 2 lịch ca mỗi ngày

- Mỗi ngày mỗi nhân viên có 1 `VN Employee Shift Instance` (SI) sinh trước 14 ngày. Hai SI cùng ngày
  có cửa sổ gom lượt chấm chồng nhau (`calc._filter_logs_to_window`) → một lượt chấm tính cho cả 2
  ca (gấp đôi giờ), và ngày nào cũng có 1 ca "vắng".
- `checkin_parity.pick_shift_instance` gán lượt RA vào SI có giờ kết thúc gần nhất → người Ca 2 về
  17:00 bị gán sang Ca 1.

## Thiết kế

**Dữ liệu**
- Shift Type có thêm `vn_rotation_members` (mỗi dòng một ca) + `vn_rotation_cutoff` (Time). Shift
  Type có danh sách thành viên = "nhóm ca xoay". `Ca xoay HR` = 08:30–21:00 (hợp 2 ca), thành viên
  Ca HR 1 + Ca HR 2, mốc 10:45. Phân ca nhân viên vào `Ca xoay HR` như phân ca thường.
- SI thêm `vn_rotation_group` (nhóm gốc), `vn_rotation_source` ("" / Tự động / HR chốt),
  `vn_rotation_review` (cờ cần HR xem), `vn_rotation_note`.

**Quy tắc** (`utils/shift_rotation.py`, phần thuần có test `tests/test_shift_rotation.py`)
1. Chưa có lượt VÀO → SI giữ ca nhóm (ngày vắng tính như cũ, không tính trễ theo ca nào).
2. Có VÀO, chưa có RA → ca TẠM theo giờ vào: trước 10:45 = Ca 1, từ 10:45 = Ca 2.
3. Có VÀO + RA → chốt ca có (phút trễ + phút về sớm) nhỏ nhất (đến sớm / về muộn không tính
   lệch); hoà → giữ ca tạm. Ca chốt khác ca tạm, hoặc hai ca chênh dưới 60 phút → bật
   `vn_rotation_review` + ghi chú.
4. `vn_rotation_source` = "HR chốt" → không tự đổi nữa.

| Vào – Ra | Ca 1: trễ + sớm | Ca 2: trễ + sớm | Chốt |
|---|---|---|---|
| 08:40 – 16:30 | 10' | 270' | Ca 1 |
| 13:05 – 21:00 | 275' | 5' | Ca 2 |
| 11:00 – 16:30 (Ca 1 đến trễ) | 150' | 270' | Ca 1, cờ cần xem |
| 11:00 – 21:00 (Ca 2 đến sớm) | 150' | 0' | Ca 2 |
| 12:00 – 17:00 | 210' | 240' | Ca 1, cờ cần xem |
| 08:30 – 21:00 (làm cả hai) | 0' | 0' | Ca 1, cờ cần xem (OT) |

Vì mỗi ngày chỉ có 1 SI, lượt RA luôn cùng phiên với lượt VÀO — chỉ nhãn ca của cả phiên có thể
được chỉnh lúc chấm ra.

**Điểm móc**
- `calc.persist_work_session`: gọi `shift_rotation.apply_rotation(si)` ngay sau khoá `FOR UPDATE`,
  trước khi tính → mọi đường chấm (app, máy công ty gege-seat, admin nhập bù, tính lại, job 15') đều
  qua. Lỗi ở bước này chỉ `log_error`, không chặn tính công. SI đổi `shift_type` + giờ dự kiến + cửa
  sổ (cùng hàm `derived_times` với `validate`); WS lấy lại từ SI khi tính.
- `shift._ensure_shift_instance`: SI sinh từ phân ca nhóm mang `vn_rotation_group`; ngày đã đổi sang
  ca con vẫn tính là "đã có" (không sinh SI thứ hai).
- `attendance._today_shift` (màn chấm công): ca chốt của HR → ca đó; đang chấm RA → ca sẽ chốt
  theo cặp vào–ra (`shift_if_out_at`) để cảnh báo về sớm / phiếu giải trình đúng ca; đã nhận diện
  → ca của SI; chưa → ca tạm theo giờ hiện tại.
- Kèm sửa lỗi có sẵn: `_today_shift` cũ không xét `end_date` của phân ca → sau "Đổi ca 1 ngày" có
  thể lấy nhầm ca cũ. Giờ lấy phân ca phủ đúng ngày (bắt đầu muộn nhất thắng).
- `shift.set_rotation_shift(employee, date, shift_type)` — chỉ HR Manager / System Manager: chốt ca
  1 ngày (ngày đã qua để sửa, ngày tới để xếp trước; chưa có SI thì sinh) hoặc trả về tự nhận
  (`shift_type` rỗng). Kỳ công đã khoá → từ chối. Tính lại phiên công ngay + ghi VN Audit Event.
- Hiển thị: `team_member_day_detail.rotation` (drawer ngày — dùng chung lưới chấm công team và bảng
  công tháng, có nút đổi ca cho HR Manager); bảng công tháng có `shift_type` / `rotation_source` /
  `rotation_review` từng ngày; `my_schedule` hiện ca thật của ngày đã nhận diện.

## Triển khai

1. Gộp PR gege_hr + trader-ui → `.116`: `git pull` + `bench --site erp-hr.local migrate` (custom
   field Shift Type + trường SI) + restart web/worker; trader-ui `npm run build`.
2. `bench --site erp-hr.local execute gege_hr.gege_hr.setup_ca_xoay_hr.ensure_shift_types`.
3. Chạy thử: `... setup_ca_xoay_hr.move_employees --kwargs "{'employees': [...], 'from_date': 'YYYY-MM-DD'}"`
   → xem báo cáo, rồi chạy lại với `'apply': 1`.
4. Theo dõi 2–3 ngày đầu: drawer ngày từng người, cờ "cần xem".

Lùi: phân ca lại ca cũ cho 3 người (như đổi ca thường); SI ca xoay đã sinh huỷ như khi đổi ca.

## Chưa làm

- Màn quản trị Shift Type chưa có ô nhập `vn_rotation_members` / `vn_rotation_cutoff` (sửa ở Desk
  hoặc bằng kịch bản).
- Lưới "Lịch ca team" chưa có badge ca xoay; ô ngày đã nhận diện hiện tên ca con, ngày chưa chấm hiện
  "Ca xoay HR".
