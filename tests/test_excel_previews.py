from __future__ import annotations

import time
from pathlib import Path

import openpyxl
from fastapi.testclient import TestClient
from openpyxl.styles import PatternFill

from app.config import AppConfig
from app.db import get_db
from app.main import create_app
from app.scanner import scan_library


def _create_sample_xlsx(path: Path, *, empty: bool = False, extra_row: str | None = None) -> None:
    wb = openpyxl.Workbook()
    ws0 = wb.active
    if empty:
        ws0.title = "Anni20"
    else:
        # Sheet 1 is just a 1-line note placeholder (like AKB 1Ji 59Fun)
        ws0.title = "Note"
        ws0["A1"] = "khi nào xem lại sẽ note"

        # Sheet 2 is the real representative table
        ws1 = wb.create_sheet("AKBINGO!")
        ws1.append(["Tập", "Nội dung", "Thành viên", "Ghi chú"])
        ws1.append(["408", "Mayu vs Yuki, idol mạnh nhất", "Mayu, Yuki", "Đặc biệt hay"])
        ws1.append(["410", "Giả tình huống yêu đương", "Mayu, Yuki", "Cười xỉu"])
        if extra_row:
            ws1.append(["411", extra_row, "Takamina", "Mới thêm"])
        ws1["B2"].fill = PatternFill("solid", fgColor="92D050")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))
    wb.close()


def test_excel_dedicated_page_previews_fallback_and_selective_invalidation(
    app_config: AppConfig, synthetic_vault: Path
):
    # Replace placeholder AKBINGO!.xlsx at root with a real multi-sheet workbook
    _create_sample_xlsx(synthetic_vault / "AKBINGO!.xlsx")

    # Add bên lề/AKBINGO.xlsx, empty Anni.xlsx, corrupt.xlsx, and old.xls
    bl = synthetic_vault / "bên lề"
    _create_sample_xlsx(bl / "AKBINGO.xlsx")
    _create_sample_xlsx(bl / "Anni.xlsx", empty=True)
    (bl / "Hong.xlsx").write_bytes(b"not-a-valid-zip")
    (bl / "Cu.xls").write_bytes(b"legacy-xls")

    scan_library(app_config)
    app = create_app(config=app_config, auto_init_scan=False)

    with TestClient(app) as client:
        # 1. Dedicated /excel page renders all 5 workbooks cleanly
        r_ex = client.get("/excel")
        assert r_ex.status_code == 200
        assert "Thư mục gốc" in r_ex.text
        assert "Bên lề" in r_ex.text
        assert "Sheet: AKBINGO!" in r_ex.text  # Smartly skipped 1-line Note sheet!
        assert "Sheet: Anni20" in r_ex.text
        assert "Sheet trống" in r_ex.text
        assert "Định dạng .xls" in r_ex.text
        assert "Không đọc được" in r_ex.text

        with get_db(app_config.db_path) as conn:
            root_akb = conn.execute("SELECT * FROM documents WHERE rel_path = ?", ("AKBINGO!.xlsx",)).fetchone()
            bl_akb = conn.execute("SELECT * FROM documents WHERE rel_path = ?", ("bên lề/AKBINGO.xlsx",)).fetchone()
            anni = conn.execute("SELECT * FROM documents WHERE rel_path = ?", ("bên lề/Anni.xlsx",)).fetchone()

        assert root_akb["preview_version"] == 1
        assert bl_akb["preview_version"] == 1
        assert anni["preview_version"] == 1

        # Separate cache dir from video posters
        assert (app_config.excel_previews_dir / f"{root_akb['id']}.jpg").is_file()
        assert (app_config.excel_previews_dir / f"{anni['id']}.jpg").is_file()
        assert not (app_config.posters_dir / f"{root_akb['id']}.jpg").exists()

        # Preview endpoint serves JPEG with immutable header when ?v= is present
        p_resp = client.get(f"/documents/{root_akb['id']}/preview?v=1")
        assert p_resp.status_code == 200
        assert p_resp.headers["content-type"] == "image/jpeg"
        assert "immutable" in p_resp.headers["cache-control"]

        # Detail page displays preview & sheet list
        d_resp = client.get(f"/documents/{bl_akb['id']}")
        assert d_resp.status_code == 200
        assert "Sheet đại diện:" in d_resp.text
        assert "AKBINGO!" in d_resp.text

        # 2. Modify ONLY bên lề/AKBINGO.xlsx and add a brand-new workbook -> selective refresh
        time.sleep(0.05)
        _create_sample_xlsx(bl / "AKBINGO.xlsx", extra_row="Tập mới cập nhật")
        _create_sample_xlsx(bl / "MoiThem.xlsx")
        scan_library(app_config)

        r_ex2 = client.get("/excel")
        assert r_ex2.status_code == 200
        assert "MoiThem" in r_ex2.text

        with get_db(app_config.db_path) as conn:
            root_after = conn.execute("SELECT preview_version FROM documents WHERE id = ?", (root_akb["id"],)).fetchone()
            bl_after = conn.execute("SELECT preview_version FROM documents WHERE id = ?", (bl_akb["id"],)).fetchone()
            new_doc = conn.execute("SELECT preview_version FROM documents WHERE rel_path = ?", ("bên lề/MoiThem.xlsx",)).fetchone()

        # Untouched workbook kept version 1; modified workbook bumped to version 2; new workbook got version 1
        assert root_after["preview_version"] == 1
        assert bl_after["preview_version"] == 2
        assert new_doc["preview_version"] == 1

        # Global search still finds Excel workbooks
        r_search = client.get("/search", params={"q": "AKBINGO.xlsx"})
        assert r_search.status_code == 200
        assert "AKBINGO!.xlsx" in r_search.text
        assert "bên lề/AKBINGO.xlsx" in r_search.text
