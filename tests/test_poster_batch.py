from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import AppConfig
from app.db import get_db
from app.main import create_app
from app.scanner import scan_library


def _make_bright_jpeg(color=(170, 90, 120)) -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", (320, 200), color=color)
    d = ImageDraw.Draw(im)
    d.rectangle([25, 25, 295, 175], fill=(235, 220, 195))
    d.ellipse([100, 40, 220, 160], fill=(45, 70, 110))
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_poster_progress_failure_isolation_and_retry(app_config: AppConfig):
    scan_library(app_config)
    app = create_app(config=app_config, auto_init_scan=False)

    with get_db(app_config.db_path) as conn:
        vids = conn.execute(
            "SELECT id, rel_path FROM media WHERE media_type = 'video' AND is_missing = 0 ORDER BY id ASC"
        ).fetchall()
        v1, v2, v3 = vids[0]["id"], vids[1]["id"], vids[2]["id"]
        total_vids = len(vids)

    with TestClient(app) as client:
        # 1. Initial progress shows 0/N ready
        p0 = client.get("/api/posters/progress").json()
        assert p0["total_videos"] == total_vids
        assert p0["ready_videos"] == 0
        assert p0["pending_videos"] == total_vids
        assert p0["failed_count"] == 0

        # 2. v1 gets a manual poster; v2 fails with decode_error
        r_man = client.post(
            f"/api/media/{v1}/poster",
            files={"file": ("p.jpg", _make_bright_jpeg(), "image/jpeg")},
            data={"source": "manual"},
        )
        assert r_man.status_code == 200 and r_man.json()["ok"] is True

        r_err = client.post(f"/api/media/{v2}/poster-error", data={"code": "decode_error"})
        assert r_err.status_code == 200
        assert r_err.json()["recorded"] is True

        # Reporting error on v1 (which already has valid poster) must be ignored
        r_err_v1 = client.post(f"/api/media/{v1}/poster-error", data={"code": "decode_error"})
        assert r_err_v1.json()["recorded"] is False

        # 3. mode=pending excludes v1 (ready) AND v2 (failed), so v3 is NOT blocked
        cand_pending = client.get("/api/posters/candidates", params={"mode": "pending", "limit": 50}).json()
        pending_ids = [item["id"] for item in cand_pending["items"]]
        assert v1 not in pending_ids
        assert v2 not in pending_ids
        assert v3 in pending_ids

        # mode=failed specifically returns v2 for retry
        cand_failed = client.get("/api/posters/candidates", params={"mode": "failed", "limit": 50}).json()
        assert [item["id"] for item in cand_failed["items"]] == [v2]

        # Library UI displays progress bar, failed reason, and manual link
        lib = client.get("/library")
        assert lib.status_code == 200
        assert f"1/{total_vids} clip" in lib.text
        assert "Thử lại 1 clip lỗi" in lib.text
        assert "Trình duyệt không giải mã được codec/clip" in lib.text

        # 4. Manually setting poster on failed clip v2 clears error and increments ready count
        r_fix = client.post(
            f"/api/media/{v2}/poster",
            files={"file": ("p.jpg", _make_bright_jpeg((100, 140, 180)), "image/jpeg")},
            data={"source": "manual"},
        )
        assert r_fix.status_code == 200 and r_fix.json()["ok"] is True
        p_after = client.get("/api/posters/progress").json()
        assert p_after["ready_videos"] == 2
        assert p_after["failed_count"] == 0

        # 5. If cached poster file is deleted externally, progress truthfully reflects disk state
        (app_config.posters_dir / f"{v2}.jpg").unlink()
        p_deleted = client.get("/api/posters/progress").json()
        assert p_deleted["ready_videos"] == 1
