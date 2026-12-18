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


def test_excel_custom_cover_upload_vault_pick_preserve_and_reset(tmp_path: Path):
    import io
    import json
    from PIL import Image

    from app.db import init_db

    src = tmp_path / "vault"
    (src / "bên lề").mkdir(parents=True)
    wb_path = src / "bên lề" / "Shukan.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Shukan"
    ws.append(["Tập", "Tên"])
    ws.append(["001", "Mở màn"])
    wb.save(str(wb_path))

    # Also add a real photo in the vault so we can test picking from library
    vault_photo = src / "Choibd.jpg"
    Image.new("RGB", (400, 600), (195, 70, 95)).save(vault_photo, format="JPEG")

    cfg = AppConfig(
        source_dir=src,
        data_dir=tmp_path / "data",
        max_file_bytes=1024 * 1024 * 1024,
    )
    cfg.ensure_data_dirs()
    init_db(cfg.db_path, posters_dir=cfg.posters_dir)
    scan_library(cfg)

    app = create_app(cfg, auto_init_scan=False, enable_watcher=False)
    with TestClient(app) as client:
        assert client.get("/excel").status_code == 200
        with get_db(cfg.db_path) as conn:
            doc = dict(conn.execute("SELECT * FROM documents WHERE doc_kind = 'excel'").fetchone())
            photo = dict(conn.execute("SELECT * FROM media WHERE media_type = 'image'").fetchone())
        doc_id = doc["id"]

        # 1. Upload a custom PNG image from PC
        buf = io.BytesIO()
        Image.new("RGB", (640, 400), (40, 160, 120)).save(buf, format="PNG")
        r_up = client.post(
            f"/api/documents/{doc_id}/cover",
            files={"file": ("my_cover.png", buf.getvalue(), "image/png")},
        )
        assert r_up.status_code == 200
        up_data = r_up.json()
        assert up_data["ok"] is True
        assert up_data["preview_source"] == "custom"
        assert (cfg.covers_dir / f"doc_{doc_id}.jpg").is_file()

        # Serving /preview returns the custom greenish JPEG
        r_img = client.get(up_data["preview_url"])
        assert r_img.status_code == 200
        with Image.open(io.BytesIO(r_img.content)) as im:
            px = im.getpixel((im.width // 2, im.height // 2))
            assert px[1] > px[0] and px[1] > px[2]  # clearly green custom image

        # 2. Update framing focus
        r_focus = client.post(f"/api/documents/{doc_id}/cover", data={"focus": "50% 20%"})
        assert r_focus.status_code == 200
        assert r_focus.json()["preview_focus"] == "50% 20%"

        # 3. Edit the underlying .xlsx and rescan -> metadata refreshes, custom cover stays!
        time.sleep(0.05)
        wb2 = openpyxl.Workbook()
        ws2 = wb2.active
        ws2.title = "Shukan"
        ws2.append(["Tập", "Tên"])
        ws2.append(["001", "Mở màn"])
        ws2.append(["002", "Tập 2"])
        ws_b = wb2.create_sheet("Bonus")
        ws_b.append(["Note"])
        ws_b.append(["Thêm sheet mới"])
        wb2.save(str(wb_path))
        scan_library(cfg)
        assert client.get("/excel").status_code == 200
        with get_db(cfg.db_path) as conn:
            doc_after = dict(conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone())
        assert doc_after["preview_source"] == "custom"
        assert json.loads(doc_after["preview_meta_json"])["sheet_count"] == 2

        # 4. Pick cover from existing vault library via /api/media/covers
        r_list = client.get("/api/media/covers?q=Choibd")
        assert r_list.status_code == 200
        assert any(m["id"] == photo["id"] for m in r_list.json()["items"])

        r_pick = client.post(
            f"/api/documents/{doc_id}/cover",
            data={"media_id": str(photo["id"])},
        )
        assert r_pick.status_code == 200
        pick_data = r_pick.json()
        assert pick_data["preview_source"] == "custom"
        assert pick_data["preview_focus"] == "50% 20%"  # portrait photo smart crop

        # 5. Reset back to automatic Excel table preview
        r_reset = client.delete(f"/api/documents/{doc_id}/cover")
        assert r_reset.status_code == 200
        reset_data = r_reset.json()
        assert reset_data["preview_source"] == "auto"
        assert reset_data["preview_focus"] == "50% 0%"
        assert not (cfg.covers_dir / f"doc_{doc_id}.jpg").exists()

        r_auto_img = client.get(reset_data["preview_url"])
        assert r_auto_img.status_code == 200
        assert r_auto_img.content[:2] == b"\xff\xd8"
