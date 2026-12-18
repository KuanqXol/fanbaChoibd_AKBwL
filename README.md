# Lụy AKB — Nhật ký & kho lưu niệm AKB48 cá nhân (V1)

Blog cá nhân chạy cục bộ trên Windows (`127.0.0.1`) bằng **FastAPI + Jinja2 + SQLite**, đọc và phát trực tiếp clip/ảnh từ thư mục Google Drive đã đồng bộ trên máy (chế độ **chỉ đọc**). Mọi bài viết, ghi chú biên tập, thẻ, mục yêu thích và liên kết ghép tay được lưu riêng trong SQLite nằm ngoài thư mục đồng bộ.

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
  - `luy_akb.db` — cơ sở dữ liệu SQLite (bài viết, danh mục, biệt danh, yêu thích, ghép tay, metadata nguồn/phiên bản/căn khung poster).
  - `cache\posters\` — ảnh xem trước cho ảnh và clip (có thể xóa và tạo lại; ảnh chọn thủ công qua **Đặt khung hình làm ảnh bìa** luôn được ưu tiên giữ khi quét lại và không bị tự động ghi đè).
  - `backups\` — các bản sao lưu SQLite tạo bằng SQLite Online Backup API.
- **Ngưỡng lọc tệp lớn mặc định:** `1 GiB` (`1073741824` bytes). Các tệp vượt ngưỡng chỉ được ghi nhận tên và dung lượng, không đọc nội dung và không đưa vào thư viện phát V1.

### Đổi thư mục nguồn hoặc ngưỡng dung lượng

Sao chép `config.example.json` thành `config.local.json` (tệp này đã có trong `.gitignore`, không bị đưa lên Git) và chỉnh giá trị:

```json
{
  "source_dir": "D:\\Media\\AKB48",
  "data_dir": "",
  "max_file_bytes": 1073741824,
  "host": "127.0.0.1",
  "port": 8000
}
```

Hoặc truyền qua biến môi trường PowerShell trước khi chạy (`LUY_AKB_SOURCE_DIR`, `LUY_AKB_DATA_DIR`, `LUY_AKB_MAX_FILE_BYTES`, `LUY_AKB_PORT`).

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

1. Lưu clip `.mp4`, ảnh `.jpg/.jfif` hoặc tệp `.txt` cùng tên trong thư mục media đã cấu hình.
2. Trên web, bấm **Quét thư mục** (ở trang chủ hoặc Thư viện).
3. Mở clip mới để xem trực tiếp, sửa tiêu đề hiển thị / lưu yêu thích, hoặc bấm **Tạo bài từ mục này** → viết vài dòng → bấm **Đưa lên nhật ký**.
4. Nhấn phím `/` ở bất kỳ trang nào để nhảy nhanh vào ô tìm kiếm (hỗ trợ tiếng Việt không dấu kể cả `đ → d` và từ điển biệt danh như `anh Nam`, `Takamina`, `Du Côn`, `Mayuyu`, `dì Tuyết`…).
