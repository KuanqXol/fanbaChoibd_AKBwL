from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppConfig
from app.db import get_db
from app.main import create_app
from app.scanner import scan_library
from app.seed import seed_initial_posts


def test_end_to_end_flows_streaming_birthday_and_restart(app_config: AppConfig):
    # 1. Start app, trigger scan, seed initial posts
    app1 = create_app(config=app_config, auto_init_scan=False)
    with TestClient(app1) as c1:
        r_scan = c1.post("/scan", data={"next_url": "/library"}, headers={"Accept": "application/json"})
        assert r_scan.status_code == 200
        scan_json = r_scan.json()
        assert scan_json["ok"] is True
        assert scan_json["oversized_count"] == 1

        # Seed curated sample posts (including Birthday multi-clip post)
        c1.post("/seed", data={"next_url": "/"}, follow_redirects=False)

        # Verify Home page renders pinned post & published posts
        home = c1.get("/")
        assert home.status_code == 200
        assert "Sinh nhật Mayuyu 2026" in home.text
        assert "Mayuyu và Ditto" in home.text

        # Verify Birthday post has 4 clips + 1 image in exact order
        with get_db(app_config.db_path) as conn:
            bday = conn.execute(
                "SELECT id FROM posts WHERE seed_key = ?", ("seed:sinh-nhat-mayuyu-2026",)
            ).fetchone()
            assert bday is not None
            bday_id = bday["id"]
            pm_rows = conn.execute(
                """
                SELECT m.filename, m.media_type, pm.sort_order
                FROM post_media pm JOIN media m ON m.id = pm.media_id
                WHERE pm.post_id = ?
                ORDER BY pm.sort_order ASC
                """,
                (bday_id,),
            ).fetchall()
            assert [r["filename"] for r in pm_rows] == [
                "Mayuyu - 2026 - 1.mp4",
                "Mayuyu - 2026 - 2.mp4",
                "Mayuyu - 2026 - 3.mp4",
                "Mayuyu - 2026 - 4.mp4",
                "Choibd.jpg",
            ]

        # Each individual birthday clip is still searchable in library
        lib_search = c1.get("/library", params={"q": "Mayuyu - 2026 - 3"})
        assert lib_search.status_code == 200
        assert "Mayuyu - 2026 - 3" in lib_search.text

        # Verify HTTP Range (206 Partial Content) streaming on MP4 and image/jpeg on JFIF
        with get_db(app_config.db_path) as conn:
            vid_id = conn.execute(
                "SELECT id FROM media WHERE rel_path = ?", ("Mayuyu và Ditto.mp4",)
            ).fetchone()["id"]
            jfif_id = conn.execute(
                "SELECT id FROM media WHERE rel_path = ?", ("người đàn bà dối gian.jfif",)
            ).fetchone()["id"]

        range_resp = c1.get(f"/media/{vid_id}/file", headers={"Range": "bytes=0-1023"})
        assert range_resp.status_code == 206
        assert range_resp.headers["content-type"] == "video/mp4"
        assert range_resp.headers["content-range"].startswith("bytes 0-1023/")
        assert len(range_resp.content) == 1024

        jfif_resp = c1.get(f"/media/{jfif_id}/file")
        assert jfif_resp.status_code == 200
        assert jfif_resp.headers["content-type"] == "image/jpeg"

        # Create a new post from a clip, publish it, bookmark it, and edit it
        r_create = c1.post(
            "/posts/save",
            data={
                "title": "Bài viết kiểm thử mới",
                "summary": "Tóm tắt ngắn",
                "body": "Đoạn cảm nghĩ ban đầu",
                "saved_notes": "Ghi chú lưu",
                "saved_notes_label": "Ghi chú lưu từ tệp",
                "tags_text": "Mayuyu, kiểm thử",
                "event_date": "2015-08-25",
                "action": "publish",
                "media_id": [str(vid_id)],
                "media_caption": ["Caption trong bài"],
                "media_source_txt": ["Mayuyu và Ditto.txt"],
            },
            follow_redirects=False,
        )
        assert r_create.status_code == 303
        created_url = r_create.headers["location"].split("?")[0]
        created_id = int(created_url.rsplit("/", 1)[-1])

        # Favorite both the created post and a media clip
        c1.post(f"/posts/{created_id}/favorite", follow_redirects=False)
        c1.post(f"/media/{vid_id}/favorite", follow_redirects=False)

        # Edit a seeded post and verify re-seeding preserves user edit
        with get_db(app_config.db_path) as conn:
            ditto_post_id = conn.execute(
                "SELECT id FROM posts WHERE seed_key = ?", ("seed:mayuyu-va-ditto",)
            ).fetchone()["id"]
        c1.post(
            "/posts/save",
            data={
                "post_id": str(ditto_post_id),
                "title": "Mayuyu và Ditto (đã biên tập)",
                "body": "Lời của tôi sau khi sửa",
                "action": "publish",
                "media_id": [str(vid_id)],
                "media_caption": [""],
                "media_source_txt": ["Mayuyu và Ditto.txt"],
            },
            follow_redirects=False,
        )
        with get_db(app_config.db_path) as conn:
            seed_stats = seed_initial_posts(conn)
            assert seed_stats["created"] == 0

        # Create SQLite hot backup
        b_resp = c1.post("/backup", headers={"Accept": "application/json"})
        assert b_resp.status_code == 200
        backup_path = Path(b_resp.json()["path"])
        assert backup_path.is_file()
        assert backup_path.stat().st_size > 0

    # 2. Simulate full app restart (new FastAPI instance pointing at same SQLite data_dir)
    app2 = create_app(config=app_config, auto_init_scan=False)
    with TestClient(app2) as c2:
        p_detail = c2.get(f"/posts/{created_id}")
        assert p_detail.status_code == 200
        assert "Bài viết kiểm thử mới" in p_detail.text
        assert "25/08/2015" in p_detail.text

        saved = c2.get("/saved")
        assert saved.status_code == 200
        assert "Bài viết kiểm thử mới" in saved.text
        assert "Mayuyu và Ditto" in saved.text

        ditto_after = c2.get(f"/posts/{ditto_post_id}")
        assert "Mayuyu và Ditto (đã biên tập)" in ditto_after.text
        assert "Lời của tôi sau khi sửa" in ditto_after.text
