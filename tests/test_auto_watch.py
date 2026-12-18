from __future__ import annotations

import io
import shutil
import threading
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image

from app.config import AppConfig
from app.db import get_db, init_db
from app.main import create_app
from app.scanner import scan_library
from app.watcher import VaultWatcher


def _make_config(tmp_path: Path, watch_interval: int = 25) -> AppConfig:
    src = tmp_path / "vault"
    src.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    cfg = AppConfig(
        source_dir=src,
        data_dir=data,
        max_file_bytes=1024 * 1024 * 1024,
        watch_interval_seconds=watch_interval,
    )
    cfg.ensure_data_dirs()
    init_db(cfg.db_path, posters_dir=cfg.posters_dir)
    return cfg


def _write_image(path: Path, fmt: str = "JPEG", color: tuple[int, int, int] = (200, 120, 130)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (320, 240), color)
    im.save(path, format=fmt)


def _write_xlsx(path: Path, title: str = "Sheet1", rows: list[list[str]] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in (rows or [["Tập", "Thành viên"], ["001", "Takamina"]]):
        ws.append(r)
    wb.save(path)


def test_watcher_detects_mp4_jpg_xlsx_and_reports_per_type(tmp_path: Path):
    cfg = _make_config(tmp_path)
    (cfg.source_dir / "clip_cu.mp4").write_bytes(b"0000ftypmp42" + b"a" * 512)
    res0 = scan_library(cfg, trigger="startup")
    assert res0.ok and res0.video_count == 1

    watcher = VaultWatcher(cfg, settle_seconds=0.0)
    watcher.prime_baseline()
    assert watcher.check_once() is None

    # Drop 1 MP4 + 1 JPG + 1 XLSX while app is running
    (cfg.source_dir / "clip_moi.mp4").write_bytes(b"0000ftypmp42" + b"b" * 1024)
    _write_image(cfg.source_dir / "anh_moi.jpg", "JPEG")
    _write_xlsx(cfg.source_dir / "bên lề" / "BangMoi.xlsx")

    res1 = watcher.check_once()
    assert res1 is not None and res1.ok
    assert res1.new_videos == 1
    assert res1.new_images == 1
    assert res1.new_docs == 1
    assert res1.new_excel == 1
    assert res1.total_new_all == 3
    assert "1 video" in res1.change_summary_vi
    assert "1 ảnh" in res1.change_summary_vi
    assert "1 tài liệu (1 Excel)" in res1.change_summary_vi

    app = create_app(cfg, auto_init_scan=False, enable_watcher=False)
    with TestClient(app) as client:
        r = client.get("/api/changes?since=0")
        assert r.status_code == 200
        payload = r.json()
        assert payload["has_new"] is True
        assert payload["event_id"] == 1
        ev = payload["event"]
        assert ev["new_videos"] == 1
        assert ev["new_images"] == 1
        assert ev["new_excel"] == 1
        urls = [lk["url"] for lk in ev["links"]]
        assert "/library?only_new=1" in urls
        assert "/excel" in urls


def test_adding_only_xlsx_reports_one_new_document_not_zero(tmp_path: Path):
    cfg = _make_config(tmp_path)
    (cfg.source_dir / "clip_goc.mp4").write_bytes(b"0000ftypmp42" + b"x" * 256)
    scan_library(cfg, trigger="startup")

    _write_xlsx(cfg.source_dir / "bên lề" / "ChiThemExcel.xlsx")

    app = create_app(cfg, auto_init_scan=False, enable_watcher=False)
    with TestClient(app) as client:
        r = client.post("/scan", data={"next_url": "/excel"}, follow_redirects=False)
        assert r.status_code == 303
        loc = r.headers["location"]
        from urllib.parse import unquote
        decoded = unquote(loc)
        assert "1 tài liệu (1 Excel) mới" in decoded
        assert "+0 mới" not in decoded

        r_excel = client.get("/excel")
        assert r_excel.status_code == 200
        assert "ChiThemExcel" in r_excel.text


def test_startup_scan_detects_files_added_while_app_was_closed(tmp_path: Path):
    cfg = _make_config(tmp_path)
    (cfg.source_dir / "clip1.mp4").write_bytes(b"0000ftypmp42" + b"1" * 300)

    # First session seeds existing catalog
    app1 = create_app(cfg, auto_init_scan=True, enable_watcher=False)
    with TestClient(app1) as c1:
        assert c1.get("/library").status_code == 200

    # App is now closed — drop a new MP4 and XLSX
    (cfg.source_dir / "clip_offline.mp4").write_bytes(b"0000ftypmp42" + b"2" * 500)
    _write_xlsx(cfg.source_dir / "bên lề" / "OfflineBook.xlsx")

    # Second session starts on existing DB -> must detect new files immediately on startup!
    app2 = create_app(cfg, auto_init_scan=True, enable_watcher=False)
    with TestClient(app2) as c2:
        lib_html = c2.get("/library").text
        assert "clip_offline" in lib_html
        excel_html = c2.get("/excel").text
        assert "OfflineBook" in excel_html

        ev_data = c2.get("/api/changes?since=0").json()
        assert ev_data["has_new"] is True
        assert ev_data["event"]["trigger"] == "startup"
        assert ev_data["event"]["new_videos"] == 1
        assert ev_data["event"]["new_excel"] == 1


def test_temp_partial_files_ignored_then_indexed_on_rename(tmp_path: Path):
    cfg = _make_config(tmp_path)
    (cfg.source_dir / "base.mp4").write_bytes(b"0000ftypmp42" + b"a" * 300)
    scan_library(cfg, trigger="startup")

    watcher = VaultWatcher(cfg, settle_seconds=0.0)
    watcher.prime_baseline()

    # Create temporary / partial download files
    (cfg.source_dir / "~$Book.xlsx").write_bytes(b"lock")
    partial_mp4 = cfg.source_dir / "new_live.mp4.crdownload"
    partial_mp4.write_bytes(b"0000ftypmp42" + b"z" * 400)
    (cfg.source_dir / "downloading.part").write_bytes(b"partial")
    (cfg.source_dir / "scratch.tmp").write_bytes(b"tmp")

    # Watcher snapshot ignores temp files completely
    assert watcher.check_once() is None
    res_manual = scan_library(cfg, trigger="manual")
    assert res_manual.new_count == 0
    assert res_manual.new_docs == 0
    assert res_manual.skipped_temp_count >= 4

    # Rename partial file to final .mp4 -> recognized cleanly as exactly 1 video
    final_mp4 = cfg.source_dir / "new_live.mp4"
    partial_mp4.rename(final_mp4)
    res_final = watcher.check_once()
    assert res_final is not None and res_final.ok
    assert res_final.new_videos == 1
    assert res_final.video_count == 2


def test_png_webp_pdf_docx_and_unsupported_ext_reporting(tmp_path: Path):
    cfg = _make_config(tmp_path)
    _write_image(cfg.source_dir / "stage.png", "PNG", (80, 140, 210))
    _write_image(cfg.source_dir / "encore.webp", "WEBP", (180, 90, 120))
    (cfg.source_dir / "m").mkdir(parents=True, exist_ok=True)
    (cfg.source_dir / "m" / "Score.pdf").write_bytes(b"%PDF-1.4\n%test\n")
    (cfg.source_dir / "bên lề").mkdir(parents=True, exist_ok=True)
    (cfg.source_dir / "bên lề" / "GhiChu.docx").write_bytes(b"PK\x03\x04docx")
    (cfg.source_dir / "archive.zip").write_bytes(b"PK\x03\x04zip")

    res = scan_library(cfg, trigger="startup")
    assert res.ok
    assert res.image_count == 2
    assert res.new_pdf == 1
    assert res.new_word == 1
    assert res.unsupported_ext_count == 1

    app = create_app(cfg, auto_init_scan=False, enable_watcher=False)
    with TestClient(app) as client:
        with get_db(cfg.db_path) as conn:
            imgs = [dict(r) for r in conn.execute("SELECT id, ext, mime_type FROM media WHERE media_type='image'").fetchall()]
        mimes = {r["ext"]: r["mime_type"] for r in imgs}
        assert mimes[".png"] == "image/png"
        assert mimes[".webp"] == "image/webp"

        for img in imgs:
            r_poster = client.get(f"/media/{img['id']}/poster")
            assert r_poster.status_code == 200
            assert r_poster.headers["content-type"].startswith("image/jpeg")

        settings_html = client.get("/settings").text
        assert "archive.zip" in settings_html
        assert "Tệp định dạng chưa hỗ trợ" in settings_html


def test_concurrent_manual_and_watcher_scans_do_not_duplicate_or_overwrite(tmp_path: Path):
    cfg = _make_config(tmp_path)
    (cfg.source_dir / "clip_a.mp4").write_bytes(b"0000ftypmp42" + b"a" * 300)
    scan_library(cfg, trigger="startup")

    # Mark a manual poster and edit title
    with get_db(cfg.db_path) as conn:
        row = conn.execute("SELECT id FROM media WHERE rel_path = 'clip_a.mp4'").fetchone()
        mid = int(row["id"])
        conn.execute(
            "UPDATE media SET display_title = 'Tiêu đề đã sửa', title_edited = 1, poster_source = 'manual' WHERE id = ?",
            (mid,),
        )
    _write_image(cfg.posters_dir / f"{mid}.jpg", "JPEG")

    watcher = VaultWatcher(cfg, settle_seconds=0.0)
    watcher.prime_baseline()

    # Add a new file and run manual scan + watcher simultaneously
    (cfg.source_dir / "clip_b.mp4").write_bytes(b"0000ftypmp42" + b"b" * 300)
    results = []

    def run_manual():
        results.append(scan_library(cfg, trigger="manual"))

    def run_watch():
        results.append(watcher.check_once())

    t1 = threading.Thread(target=run_manual)
    t2 = threading.Thread(target=run_watch)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    with get_db(cfg.db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM media").fetchone()[0]
        edited = conn.execute("SELECT display_title, poster_source FROM media WHERE id = ?", (mid,)).fetchone()
    assert cnt == 2
    assert edited["display_title"] == "Tiêu đề đã sửa"
    assert edited["poster_source"] == "manual"


def test_drive_inaccessible_keeps_catalog_and_recovers(tmp_path: Path):
    cfg = _make_config(tmp_path)
    (cfg.source_dir / "keep_me.mp4").write_bytes(b"0000ftypmp42" + b"k" * 300)
    scan_library(cfg, trigger="startup")

    watcher = VaultWatcher(cfg, settle_seconds=0.0)
    watcher.prime_baseline()

    # Simulate Drive unmount / disconnect by moving source_dir aside
    backup_vault = tmp_path / "vault_offline"
    shutil.move(str(cfg.source_dir), str(backup_vault))

    res_down = watcher.check_once()
    assert res_down is not None and not res_down.ok

    with get_db(cfg.db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM media WHERE is_missing = 0").fetchone()[0]
        err = conn.execute("SELECT value FROM app_settings WHERE key = 'last_scan_error'").fetchone()["value"]
    assert cnt == 1
    assert err != ""

    # Drive comes back online with a new file
    shutil.move(str(backup_vault), str(cfg.source_dir))
    (cfg.source_dir / "after_recovery.mp4").write_bytes(b"0000ftypmp42" + b"r" * 300)

    res_up = watcher.check_once()
    assert res_up is not None and res_up.ok
    assert res_up.new_videos == 1
    assert res_up.video_count == 2
    with get_db(cfg.db_path) as conn:
        err_after = conn.execute("SELECT value FROM app_settings WHERE key = 'last_scan_error'").fetchone()["value"]
    assert err_after == ""
