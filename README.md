# Lụy AKB — Nhật ký & kho lưu niệm AKB48 cá nhân

Blog cá nhân chạy cục bộ trên Windows (`127.0.0.1`) bằng **FastAPI + Jinja2 + SQLite**, đọc và phát trực tiếp clip/ảnh/tài liệu từ thư mục Google Drive đã đồng bộ trên máy (chế độ **chỉ đọc**). Mọi bài viết, ghi chú biên tập, thẻ, mục yêu thích và liên kết ghép tay được lưu riêng trong SQLite nằm ngoài thư mục đồng bộ.

---

## 1. Cài đặt lần đầu (PowerShell)

Yêu cầu: **Python 3.11+** trên Windows.

```powershell
# Cách 1: Dùng uv (nhanh)
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

# Cách 2: Dùng python -m venv chuẩn
# python -m venv .venv
# .\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Trong thư mục repo, sao chép `config.example.json` thành `config.local.json` và chỉnh `source_dir` tới thư mục media trên máy. Xem phần cấu hình bên dưới.

## 2. Mở ứng dụng hằng ngày

Sau lần cài đặt đầu tiên, chỉ cần chạy script khởi động gọn:

```powershell
.\run.ps1
```

- Địa chỉ mặc định: **http://127.0.0.1:8000** (script sẽ tự mở trình duyệt sau ~2 giây; thêm `-NoBrowser` nếu không muốn tự mở, hoặc `-Port 8080` để đổi cổng).
- **Cách dừng ứng dụng:** Bấm `Ctrl + C` trong cửa sổ PowerShell đang chạy.

Hoặc chạy trực tiếp bằng uvicorn:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

---

## 3. Vị trí dữ liệu & cách đổi cấu hình

Ứng dụng tách bạch hoàn toàn mã nguồn, kho media và dữ liệu biên tập:

- **Kho media nguồn (chỉ đọc):** lấy từ `source_dir` trong cấu hình local, mặc định là thư mục `AKB48` trong thư mục người dùng.
- **Thư mục dữ liệu riêng của ứng dụng:** mặc định `%LOCALAPPDATA%\LuyAKB` (ví dụ `C:\Users\<tên>\AppData\Local\LuyAKB`)
  - `luy_akb.db` — cơ sở dữ liệu SQLite (bài viết, danh mục media/tài liệu/ghi chú, biệt danh, yêu thích, ghép tay, trạng thái ảnh bìa).
  - `cache\posters\` — ảnh xem trước cho ảnh và clip (có thể xóa và tạo lại; ảnh chọn thủ công qua **Đặt khung hình làm ảnh bìa** luôn được ưu tiên giữ khi quét lại và không bị tự động ghi đè).
  - `cache\excel_previews\` — ảnh xem trước cho từng workbook `.xlsx/.xls`, tách riêng với poster video và tự làm mới theo `mtime`/`size` khi tệp Excel thay đổi.
  - `backups\` — các bản sao lưu SQLite tạo bằng SQLite Online Backup API.
- **Định dạng nhận diện:** Video `.mp4` · Ảnh `.jpg`, `.jpeg`, `.jfif`, `.png`, `.webp` · Tài liệu `.xlsx`, `.xls`, `.pdf`, `.docx`, `.doc` · Ghi chú `.txt`. Các tệp tạm (`~$*`, `.tmp`, `.part`, `.crdownload`) bị bỏ qua an toàn; các định dạng chưa hỗ trợ được liệt kê riêng trong **Kho & Sao lưu**.
- **Ngưỡng lọc tệp lớn mặc định:** `1 GiB` (`1073741824` bytes). Các tệp vượt ngưỡng được ghi nhận là **Video dài** (không đọc nội dung, mở trực tiếp bằng trình phát ngoài trên Windows).
- **Tự nhận tệp mới:** Khi mở ứng dụng, app luôn quét kiểm tra tệp mới ngay cả khi SQLite đã có dữ liệu. Trong lúc ứng dụng đang chạy, bộ theo dõi nhẹ định kỳ kiểm tra kho nguồn mặc định mỗi **25 giây** (chờ tệp ghi ổn định trước khi nhập), rồi hiện thông báo gọn theo từng loại (video / ảnh / tài liệu) mà không làm gián đoạn việc đọc, xem clip hay soạn bài.

### Đổi thư mục nguồn, ngưỡng dung lượng hoặc chu kỳ tự theo dõi

Sao chép `config.example.json` thành `config.local.json` (tệp này đã có trong `.gitignore`, không bị đưa lên Git) và chỉnh giá trị:

```json
{
  "source_dir": "D:\\Media\\AKB48",
  "data_dir": "",
  "max_file_bytes": 1073741824,
  "host": "127.0.0.1",
  "port": 8000,
  "watch_interval_seconds": 25
}
```

Hoặc truyền qua biến môi trường PowerShell trước khi chạy (`LUY_AKB_SOURCE_DIR`, `LUY_AKB_DATA_DIR`, `LUY_AKB_MAX_FILE_BYTES`, `LUY_AKB_PORT`, `LUY_AKB_WATCH_INTERVAL`). Đặt `"watch_interval_seconds": 0` (hoặc `LUY_AKB_WATCH_INTERVAL=0`) để tắt kiểm tra định kỳ khi chỉ muốn dùng nút **Quét thư mục ngay**.

---

## 4. Sao lưu & Khôi phục dữ liệu biên tập

- **Tạo bản sao lưu an toàn (ngay cả khi web đang mở):**
  - Mở trang **Kho & Sao lưu** (`http://127.0.0.1:8000/settings`) → bấm **Tạo bản sao lưu SQLite**.
  - Bản sao nhất quán được tạo bằng `sqlite3.Connection.backup()` trong `%LOCALAPPDATA%\LuyAKB\backups\luy_akb_manual_YYYYMMDD_HHMMSS.db`.
- **Khôi phục từ bản sao lưu:**
  1. Dừng ứng dụng (`Ctrl + C`).
  2. Sao chép tệp backup mong muốn đè lên `%LOCALAPPDATA%\LuyAKB\luy_akb.db` (xóa các tệp `-wal` và `-shm` đi kèm nếu có).
  3. Khởi động lại bằng `.\run.ps1`.

---

## 5. Chạy kiểm thử tự động

Bộ test dùng thư mục fixture tổng hợp (`tmp_path`), hoàn toàn không chạm vào kho Drive thật:

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## 6. Quy trình dùng nhanh hằng ngày

1. Lưu clip `.mp4`, ảnh (`.jpg/.jfif/.png/.webp`), workbook `.xlsx`, tài liệu `.pdf/.docx` hoặc `.txt` cùng tên vào thư mục nguồn.
2. App sẽ tự nhận tệp mới sau khoảng **25 giây** (hoặc khi mở lại app) và hiện thông báo gọn theo từng loại cùng lối mở nhanh; bạn vẫn có thể bấm **Quét thư mục ngay** bất cứ lúc nào.
3. Trong **Thư viện**, dùng thanh tiến độ ảnh bìa để bấm **Tạo ảnh bìa còn thiếu** (theo lô 20 hoặc chạy hết), thử lại clip lỗi, hoặc mở clip để chọn khung hình thủ công.
4. Vào mục **Excel** trong Thư viện (`/excel`) để duyệt các workbook bằng ảnh xem trước bảng và mở trực tiếp bằng Excel trên Windows.
5. Mở clip mới để xem trực tiếp, sửa tiêu đề hiển thị / lưu yêu thích, hoặc bấm **Tạo bài từ mục này** → viết vài dòng → bấm **Đưa lên nhật ký**.
6. Nhấn phím `/` ở bất kỳ trang nào để nhảy nhanh vào ô tìm kiếm toàn kho (bài viết, clip & ảnh, tài liệu Excel/PDF/Word và ghi chú; hỗ trợ tiếng Việt không dấu kể cả `đ → d` và từ điển biệt danh như `anh Nam`, `Takamina`, `Du Côn`, `Mayuyu`, `dì Tuyết`…).
