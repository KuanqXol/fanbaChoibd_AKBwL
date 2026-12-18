from __future__ import annotations

import io
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import AppConfig
from app.db import get_db, init_db
from app.main import create_app
from app.scanner import scan_library
from app.seed import seed_initial_posts


def _make_jpeg(color=(180, 90, 110), size=(320, 200), draw_pattern: bool = True) -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", size, color=color)
    if draw_pattern:
        draw = ImageDraw.Draw(im)
        draw.rectangle([20, 20, size[0] - 20, size[1] - 20], fill=(240, 225, 200))
        draw.ellipse([size[0] // 3, size[1] // 4, size[0] * 2 // 3, size[1] * 3 // 4], fill=(40, 60, 100))
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_poster_precedence_dark_rejection_cache_bust_and_rescan(app_config: AppConfig):
    scan_library(app_config)
    app = create_app(config=app_config, auto_init_scan=False)

    with get_db(app_config.db_path) as conn:
        vid_id = conn.execute(
            "SELECT id FROM media WHERE rel_path = ?", ("Mayuyu và Ditto.mp4",)
        ).fetchone()["id"]

    with TestClient(app) as client:
        # 1. Auto upload of pure black frame must be rejected cleanly
        black_jpg = _make_jpeg(color=(0, 0, 0), draw_pattern=False)
        r_dark = client.post(
            f"/api/media/{vid_id}/poster",
            files={"file": ("poster.jpg", black_jpg, "image/jpeg")},
            data={"source": "auto"},
        )
        assert r_dark.status_code == 200
        assert r_dark.json()["skipped"] is True
        assert r_dark.json()["reason"] == "dark_frame"
        assert not (app_config.posters_dir / f"{vid_id}.jpg").exists()

        # 2. Auto upload of bright detailed frame succeeds with v=1
        bright_jpg = _make_jpeg(color=(190, 110, 120), draw_pattern=True)
        r_auto = client.post(
            f"/api/media/{vid_id}/poster",
            files={"file": ("poster.jpg", bright_jpg, "image/jpeg")},
            data={"source": "auto", "focus": "50% 35%"},
        )
        assert r_auto.status_code == 200
        auto_data = r_auto.json()
        assert auto_data["ok"] is True
        assert auto_data["skipped"] is False
        assert auto_data["poster_source"] == "auto"
        assert auto_data["poster_version"] == 1
        assert auto_data["poster_url"] == f"/media/{vid_id}/poster?v=1"

        # 3. Manual upload overwrites auto poster, increments version -> v=2, sets portrait focus
        manual_jpg = _make_jpeg(color=(60, 120, 180), size=(240, 360), draw_pattern=True)
        r_manual = client.post(
            f"/api/media/{vid_id}/poster",
            files={"file": ("poster.jpg", manual_jpg, "image/jpeg")},
            data={"source": "manual", "focus": "50% 20%"},
        )
        assert r_manual.status_code == 200
        man_data = r_manual.json()
        assert man_data["ok"] is True
        assert man_data["poster_source"] == "manual"
        assert man_data["poster_version"] == 2
        assert man_data["poster_focus"] == "50% 20%"
        assert man_data["poster_url"] == f"/media/{vid_id}/poster?v=2"

        # Serving with ?v=2 returns immutable cache header
        p_resp = client.get(man_data["poster_url"])
        assert p_resp.status_code == 200
        assert "immutable" in p_resp.headers.get("cache-control", "")

        # 4. Subsequent auto capture MUST NOT overwrite manual poster
        r_auto2 = client.post(
            f"/api/media/{vid_id}/poster",
            files={"file": ("poster.jpg", bright_jpg, "image/jpeg")},
            data={"source": "auto"},
        )
        assert r_auto2.status_code == 200
        assert r_auto2.json()["skipped"] is True
        assert r_auto2.json()["poster_source"] == "manual"
        assert r_auto2.json()["poster_version"] == 2

    # 5. Rescanning vault preserves manual poster metadata & file
    scan_library(app_config)
    with get_db(app_config.db_path) as conn:
        row = conn.execute(
            "SELECT poster_source, poster_version, poster_focus FROM media WHERE id = ?",
            (vid_id,),
        ).fetchone()
        assert row["poster_source"] == "manual"
        assert row["poster_version"] == 2
        assert row["poster_focus"] == "50% 20%"
    assert (app_config.posters_dir / f"{vid_id}.jpg").is_file()


def test_legacy_db_migration_preserves_existing_poster(tmp_path: Path):
    """Simulate upgrading a GĐ 1 DB (without poster_* columns) that already has a cached poster."""
    data_dir = tmp_path / "legacy_data"
    posters_dir = data_dir / "cache" / "posters"
    posters_dir.mkdir(parents=True)
    db_path = data_dir / "luy_akb.db"

    # Build minimal GĐ 1 schema WITHOUT poster_source / poster_version / poster_focus
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE media (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rel_path TEXT NOT NULL UNIQUE,
            dir_rel TEXT NOT NULL DEFAULT '',
            collection_group TEXT NOT NULL DEFAULT 'root',
            collection_label TEXT NOT NULL DEFAULT 'Góc tổng hợp',
            filename TEXT NOT NULL,
            stem TEXT NOT NULL,
            ext TEXT NOT NULL,
            media_type TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            mtime_ns INTEGER NOT NULL DEFAULT 0,
            display_title TEXT NOT NULL,
            title_edited INTEGER NOT NULL DEFAULT 0,
            source_caption TEXT NOT NULL DEFAULT '',
            paired_txt_rel_path TEXT,
            txt_match_mode TEXT NOT NULL DEFAULT 'none',
            txt_candidates_json TEXT NOT NULL DEFAULT '[]',
            txt_content TEXT NOT NULL DEFAULT '',
            txt_mtime_ns INTEGER,
            user_note TEXT NOT NULL DEFAULT '',
            tags_text TEXT NOT NULL DEFAULT '',
            is_favorite INTEGER NOT NULL DEFAULT 0,
            is_missing INTEGER NOT NULL DEFAULT 0,
            first_seen_scan INTEGER NOT NULL DEFAULT 1,
            last_seen_scan INTEGER NOT NULL DEFAULT 1,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            search_text TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO media (
            id, rel_path, filename, stem, ext, media_type, mime_type,
            display_title, first_seen_at, last_seen_at
        ) VALUES (
            7, 'clip.mp4', 'clip.mp4', 'clip', '.mp4', 'video', 'video/mp4',
            'Clip cũ', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
        );
        """
    )
    conn.commit()
    conn.close()

    # Pre-existing poster file from GĐ 1
    (posters_dir / "7.jpg").write_bytes(_make_jpeg())

    # Run GĐ 2A init_db migration
    init_db(db_path, posters_dir=posters_dir)

    with get_db(db_path) as c2:
        row = c2.execute(
            "SELECT display_title, poster_source, poster_version FROM media WHERE id = 7"
        ).fetchone()
        assert row["display_title"] == "Clip cũ"
        assert row["poster_source"] == "legacy"
        assert row["poster_version"] > 0


def test_editorial_home_collections_album_lazy_load_and_missing_media(app_config: AppConfig, synthetic_vault: Path):
    scan_library(app_config)
    with get_db(app_config.db_path) as conn:
        seed_initial_posts(conn)

    app = create_app(config=app_config, auto_init_scan=False)
    with TestClient(app) as client:
        # 1. Home page: pinned post appears ONCE (in hero, NOT repeated in journal-grid)
        home = client.get("/")
        assert home.status_code == 200
        assert "hero-editorial" in home.text
        assert home.text.count("Sinh nhật Mayuyu 2026 — bốn đoạn ký ức và một tấm ảnh") == 2  # alt + h1 in hero only!
        assert "Mayuki" in home.text
        # Home page must NOT instantiate any <video> element
        assert "<video" not in home.text

        # 2. Library dir_prefix filter works for Mayuki collection link
        mayuki_lib = client.get("/library", params={"dir": "xào cúp pồ/Mayuki"})
        assert mayuki_lib.status_code == 200
        assert "Mayuyu - 2026 - 1" in mayuki_lib.text
        assert "Dokkiri hỏng đàn" not in mayuki_lib.text
        assert "<video" not in mayuki_lib.text

        # 3. Search on Home hides hero and puts search results as main content
        search_home = client.get("/", params={"q": "Mayuyu"})
        assert search_home.status_code == 200
        assert "hero-editorial" not in search_home.text
        assert "Mayuyu và Ditto" in search_home.text

        # 4. Birthday album post: 5 WAI-ARIA tabs, preload="none", inactive clips use data-src (no eager src)
        with get_db(app_config.db_path) as conn:
            bday_id = conn.execute(
                "SELECT id FROM posts WHERE seed_key = ?", ("seed:sinh-nhat-mayuyu-2026",)
            ).fetchone()["id"]
            clip1_id = conn.execute(
                "SELECT id FROM media WHERE rel_path = ?",
                ("xào cúp pồ/Mayuki/sinh nhật/Mayuyu - 2026 - 1.mp4",),
            ).fetchone()["id"]
            clip2_id = conn.execute(
                "SELECT id FROM media WHERE rel_path = ?",
                ("xào cúp pồ/Mayuki/sinh nhật/Mayuyu - 2026 - 2.mp4",),
            ).fetchone()["id"]

        album = client.get(f"/posts/{bday_id}")
        assert album.status_code == 200
        assert 'role="tablist"' in album.text
        assert 'id="album-tab-4"' in album.text
        assert 'preload="none"' in album.text
        assert f'src="/media/{clip1_id}/file"' in album.text
        assert f'data-src="/media/{clip2_id}/file"' in album.text
        assert f' src="/media/{clip2_id}/file"' not in album.text
        assert f'\nsrc="/media/{clip2_id}/file"' not in album.text

        # 5. Missing media in post: delete clip1 in synthetic vault, rescan -> post still opens with notes & warning
        (synthetic_vault / "xào cúp pồ" / "Mayuki" / "sinh nhật" / "Mayuyu - 2026 - 1.mp4").unlink()
        scan_library(app_config)

        album_missing = client.get(f"/posts/{bday_id}")
        assert album_missing.status_code == 200
        assert "Tệp tạm thiếu" in album_missing.text
        assert "Ghi chú sinh nhật phần 1" in album_missing.text
