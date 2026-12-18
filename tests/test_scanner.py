from __future__ import annotations

import shutil
from pathlib import Path

from app.config import AppConfig
from app.db import get_db
from app.scanner import scan_library
from app.services import (
    get_media_by_id,
    relink_missing_media,
    save_post,
    set_manual_txt_link,
    update_media_metadata,
)


def test_double_scan_idempotent_and_preserves_edits(app_config: AppConfig):
    first = scan_library(app_config)
    assert first.ok is True
    assert first.total_media == 11  # 9 mp4 + 2 images (jfif + Choibd.jpg)
    assert first.new_count == 11
    assert first.oversized_count == 1  # Huge Saitama Disc 7.mkv
    assert first.outside_v1_count == 1  # AKBINGO!.xlsx (desktop.ini and ~$ ignored)
    assert first.collection_notes_count == 1  # 1 - note.txt

    # Edit title, add user note, favorite a media item
    with get_db(app_config.db_path) as conn:
        row = conn.execute(
            "SELECT id FROM media WHERE rel_path = ?", ("Mayuyu và Ditto.mp4",)
        ).fetchone()
        mid = row["id"]
        update_media_metadata(conn, mid, "Mayuyu & Ditto (đã sửa)", "Ghi chú cá nhân", "Mayuyu, Ditto")
        conn.execute("UPDATE media SET is_favorite = 1 WHERE id = ?", (mid,))

    # Second scan on identical vault must be idempotent and preserve user edits
    second = scan_library(app_config)
    assert second.ok is True
    assert second.total_media == 11
    assert second.new_count == 0
    assert second.updated_count == 0
    assert second.unchanged_count == 11
    assert second.missing_count == 0

    with get_db(app_config.db_path) as conn:
        item = get_media_by_id(conn, mid)
        assert item["display_title"] == "Mayuyu & Ditto (đã sửa)"
        assert item["user_note"] == "Ghi chú cá nhân"
        assert item["is_favorite"] == 1


def test_case_insensitive_and_manual_txt_pairing_survives_rescan(app_config: AppConfig):
    scan_library(app_config)

    with get_db(app_config.db_path) as conn:
        dokkiri = conn.execute(
            "SELECT * FROM media WHERE rel_path = ?", ("akbingo/Dokkiri hỏng đàn.mp4",)
        ).fetchone()
        assert dokkiri is not None
        assert dokkiri["txt_match_mode"] == "auto"
        assert dokkiri["paired_txt_rel_path"] == "akbingo/dokkiri hỏng đàn.txt"
        assert "Tổng lùn" in dokkiri["txt_content"]

        # Known manual pairing for SayuMai
        sayumai = conn.execute(
            "SELECT * FROM media WHERE rel_path = ?",
            ("xào cúp pồ/SayuMai/OPV Sự Thật Là Thật - SayuMai.mp4",),
        ).fetchone()
        assert sayumai is not None
        assert sayumai["txt_match_mode"] == "manual"
        assert sayumai["paired_txt_rel_path"] == "xào cúp pồ/SayuMai/New Text Document.txt"
        assert "ghép tay" in sayumai["txt_content"]

        # Create another explicit manual pairing and verify it persists after rescan
        dh = conn.execute(
            "SELECT id FROM media WHERE rel_path = ?", ("Đại hội thể thao 2015.mp4",)
        ).fetchone()
        set_manual_txt_link(conn, app_config, dh["id"], "TakaYuu - cặp đôi 3 mét.txt")

    scan_library(app_config)
    with get_db(app_config.db_path) as conn:
        sayumai_after = conn.execute(
            "SELECT * FROM media WHERE rel_path = ?",
            ("xào cúp pồ/SayuMai/OPV Sự Thật Là Thật - SayuMai.mp4",),
        ).fetchone()
        assert sayumai_after["txt_match_mode"] == "manual"
        assert sayumai_after["paired_txt_rel_path"] == "xào cúp pồ/SayuMai/New Text Document.txt"

        dh_after = conn.execute(
            "SELECT * FROM media WHERE rel_path = ?", ("Đại hội thể thao 2015.mp4",)
        ).fetchone()
        assert dh_after["txt_match_mode"] == "manual"
        assert dh_after["paired_txt_rel_path"] == "TakaYuu - cặp đôi 3 mét.txt"


def test_add_new_mp4_and_txt_discovered_on_rescan(app_config: AppConfig, synthetic_vault: Path):
    scan_library(app_config)

    # Drop a brand new clip + matching TXT into vault
    (synthetic_vault / "Khoảnh khắc mới 2026.mp4").write_bytes(b"0000ftypmp42" + b"Z" * 1024)
    (synthetic_vault / "khoảnh khắc mới 2026.txt").write_text("Cảm nghĩ vừa viết xong!", encoding="utf-8")

    res = scan_library(app_config)
    assert res.ok is True
    assert res.new_count == 1
    assert res.total_media == 12

    with get_db(app_config.db_path) as conn:
        row = conn.execute(
            "SELECT * FROM media WHERE rel_path = ?", ("Khoảnh khắc mới 2026.mp4",)
        ).fetchone()
        assert row is not None
        assert row["paired_txt_rel_path"] == "khoảnh khắc mới 2026.txt"
        assert "Cảm nghĩ vừa viết xong!" in row["txt_content"]


def test_missing_vault_preserves_catalog_and_relink_after_rename(app_config: AppConfig, synthetic_vault: Path):
    scan_library(app_config)

    with get_db(app_config.db_path) as conn:
        row = conn.execute(
            "SELECT id FROM media WHERE rel_path = ?", ("Mayuyu và Ditto.mp4",)
        ).fetchone()
        orig_id = row["id"]
        update_media_metadata(conn, orig_id, "Tiêu đề tự đặt", "Note quan trọng", "Mayuyu")
        conn.execute("UPDATE media SET is_favorite = 1 WHERE id = ?", (orig_id,))
        post_id = save_post(
            conn,
            post_id=None,
            title="Bài viết gắn clip Ditto",
            body="Nội dung bài đã viết",
            status="published",
            media_entries=[{"media_id": orig_id, "caption": "Caption riêng"}],
        )

    # 1. Simulate temporarily inaccessible source directory
    broken_cfg = AppConfig(
        source_dir=synthetic_vault.parent / "nonexistent_drive_path",
        data_dir=app_config.data_dir,
        max_file_bytes=app_config.max_file_bytes,
    )
    err_res = scan_library(broken_cfg)
    assert err_res.ok is False
    assert "Không thể truy cập" in err_res.error

    with get_db(app_config.db_path) as conn:
        # Catalog & post remain untouched
        assert conn.execute("SELECT COUNT(*) FROM media WHERE is_missing = 0").fetchone()[0] == 11
        assert conn.execute("SELECT title FROM posts WHERE id = ?", (post_id,)).fetchone()["title"] == "Bài viết gắn clip Ditto"

    # 2. Rename the video file in the real synthetic vault & rescan
    old_file = synthetic_vault / "Mayuyu và Ditto.mp4"
    new_file = synthetic_vault / "Mayuyu_Ditto_Renamed.mp4"
    shutil.move(str(old_file), str(new_file))

    res_after_rename = scan_library(app_config)
    assert res_after_rename.ok is True
    assert res_after_rename.missing_count == 1
    assert res_after_rename.new_count == 1

    with get_db(app_config.db_path) as conn:
        missing_row = conn.execute("SELECT * FROM media WHERE id = ?", (orig_id,)).fetchone()
        new_row = conn.execute(
            "SELECT * FROM media WHERE rel_path = ?", ("Mayuyu_Ditto_Renamed.mp4",)
        ).fetchone()
        assert missing_row["is_missing"] == 1
        assert new_row is not None

        # Relink original missing record to newly discovered renamed file
        relinked = relink_missing_media(conn, app_config, orig_id, target_media_id=new_row["id"])
        assert relinked["id"] == orig_id
        assert relinked["is_missing"] == 0
        assert relinked["rel_path"] == "Mayuyu_Ditto_Renamed.mp4"
        assert relinked["display_title"] == "Tiêu đề tự đặt"
        assert relinked["user_note"] == "Note quan trọng"
        assert relinked["is_favorite"] == 1

        # Post still points to orig_id with its caption preserved
        pm = conn.execute("SELECT * FROM post_media WHERE post_id = ?", (post_id,)).fetchone()
        assert pm["media_id"] == orig_id
        assert pm["caption"] == "Caption riêng"
