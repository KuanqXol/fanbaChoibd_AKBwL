from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppConfig
from app.db import get_db
from app.main import create_app
from app.scanner import scan_library
from app.seed import seed_initial_posts


def test_mayuki_doublematsui_and_anni_collection_pages(app_config: AppConfig, synthetic_vault: Path):
    # Add Mayuki collection note + 1 long video in Mayuki (>30KB test threshold)
    mayuki_dir = synthetic_vault / "xào cúp pồ" / "Mayuki"
    (mayuki_dir / "1 - note.txt").write_text("Ghi chú Mayuki: hâm vô tư x hư vô tâm.", encoding="utf-8")
    (mayuki_dir / "171127 NICOLIVE M-S-Y.mp4").write_bytes(b"V" * 45_000)

    # Add DoubleMatsui note + clip
    dm_dir = synthetic_vault / "xào cúp pồ" / "DoubleMatsui"
    dm_dir.mkdir(parents=True, exist_ok=True)
    (dm_dir / "1 - note.txt").write_text("Ghi chú DoubleMatsui: ý định làm blog đơn giản nhẹ nhàng.", encoding="utf-8")
    (dm_dir / "dm-clip.mp4").write_bytes(b"0000ftypmp42" + b"Q" * 1024)

    # Add Anni branches
    for sub, fname in [
        ("Anni/AKB 10 anni", "kỉ niệm 10 năm ở Theater.mp4"),
        ("Anni/AKB 20 anni", "kỉ niệm 20 năm.mp4"),
        ("Anni/Team K - 20 anni", "teamK 20th core.mp4"),
        ("Anni/Team B - 20 anni", "gen3 kỉ niệm 20 năm.mp4"),
    ]:
        d = synthetic_vault / sub
        d.mkdir(parents=True, exist_ok=True)
        (d / fname).write_bytes(b"0000ftypmp42" + b"A" * 1024)

    scan_library(app_config)
    with get_db(app_config.db_path) as conn:
        seed_initial_posts(conn)
        bday_id = conn.execute(
            "SELECT id FROM posts WHERE seed_key = ?", ("seed:sinh-nhat-mayuyu-2026",)
        ).fetchone()["id"]

    app = create_app(config=app_config, auto_init_scan=False)
    with TestClient(app) as client:
        # 1. Mayuki page: inline note, birthday album with return_to, playable clips, and long video
        r_mayuki = client.get("/collections/mayuki")
        assert r_mayuki.status_code == 200
        assert "hâm vô tư x hư vô tâm" in r_mayuki.text
        assert "Ghi chú lưu từ tệp" in r_mayuki.text
        assert "Sinh nhật Mayuyu 2026" in r_mayuki.text
        assert f"/posts/{bday_id}?return_to=" in r_mayuki.text
        assert "171127 NICOLIVE M-S-Y" in r_mayuki.text
        assert "Mở trình phát ngoài" in r_mayuki.text

        # Navigating to Birthday album from Mayuki shows back button to Mayuki
        r_bday = client.get(f"/posts/{bday_id}", params={"return_to": "/collections/mayuki", "return_label": "Mayuki"})
        assert r_bday.status_code == 200
        assert "← Mayuki" in r_bday.text
        assert 'href="/collections/mayuki"' in r_bday.text

        # 2. DoubleMatsui page shows its subfolder note inline
        r_dm = client.get("/collections/doublematsui")
        assert r_dm.status_code == 200
        assert "ý định làm blog đơn giản nhẹ nhàng" in r_dm.text
        assert "xào cúp pồ/DoubleMatsui/1 - note.txt" in r_dm.text

        # Library filtered to DoubleMatsui also surfaces the inline note
        r_lib_dm = client.get("/library", params={"dir": "xào cúp pồ/DoubleMatsui"})
        assert r_lib_dm.status_code == 200
        assert "ý định làm blog đơn giản nhẹ nhàng" in r_lib_dm.text

        # 3. Anni collection clearly separates 10 năm, 20 năm, Team K, Team B
        r_anni = client.get("/collections/anni")
        assert r_anni.status_code == 200
        for branch_lbl in ("10 năm", "20 năm", "Team K", "Team B"):
            assert branch_lbl in r_anni.text

        r_anni_20 = client.get("/collections/anni", params={"branch": "Anni/AKB 20 anni"})
        assert r_anni_20.status_code == 200
        assert "kỉ niệm 20 năm" in r_anni_20.text
        assert "kỉ niệm 10 năm ở Theater" not in r_anni_20.text
