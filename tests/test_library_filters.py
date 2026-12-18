from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient

from app.config import AppConfig
from app.db import get_db
from app.main import create_app
from app.scanner import scan_library


def test_combined_filters_preserved_across_group_and_branch_switches(app_config: AppConfig, synthetic_vault: Path):
    # Add Anni 10th / 20th / Team K / Team B branches in synthetic vault
    for sub, fname in [
        ("Anni/AKB 10 anni", "kỉ niệm 10 năm ở Theater.mp4"),
        ("Anni/AKB 20 anni", "kỉ niệm 20 năm.mp4"),
        ("Anni/Team K - 20 anni", "teamK 20th core.mp4"),
        ("Anni/Team B - 20 anni", "gen3 kỉ niệm 20 năm.mp4"),
    ]:
        d = synthetic_vault / sub
        d.mkdir(parents=True, exist_ok=True)
        (d / fname).write_bytes(b"0000ftypmp42" + b"K" * 1024)
    (synthetic_vault / "Anni/Team B - 20 anni/gen3 kỉ niệm 20 năm.txt").write_text("note gen 3", encoding="utf-8")

    # Add an extra clip in xào cúp pồ WITHOUT TXT to verify intersection
    (synthetic_vault / "xào cúp pồ/clip-khong-txt.mp4").write_bytes(b"0000ftypmp42" + b"M" * 1024)

    scan_library(app_config)
    app = create_app(config=app_config, auto_init_scan=False)

    with TestClient(app) as client:
        # 1. Start with only_txt=1
        r_txt = client.get("/library", params={"only_txt": 1})
        assert r_txt.status_code == 200
        # Group chip for xào cúp pồ MUST keep only_txt=1 in its href
        assert "only_txt=1" in r_txt.text
        assert "group=x%C3%A0o+c%C3%BAp+p%E1%BB%93" in r_txt.text or "group=x%C3%A0o%20c%C3%BAp%20p%E1%BB%93" in r_txt.text

        # 2. Combined filter: group=xào cúp pồ AND only_txt=1 returns strict intersection
        r_combo = client.get("/library", params={"group": "xào cúp pồ", "only_txt": 1})
        assert r_combo.status_code == 200
        assert "Mayuyu - 2026 - 1" in r_combo.text
        assert "clip-khong-txt" not in r_combo.text
        assert "Có ghi chú TXT" in r_combo.text
        assert "Nhóm: Xào cúp pồ" in r_combo.text

        # 3. Opening a media item from filtered library passes return_to & preserves back link
        with get_db(app_config.db_path) as conn:
            mid = conn.execute(
                "SELECT id FROM media WHERE rel_path = ?",
                ("xào cúp pồ/Mayuki/sinh nhật/Mayuyu - 2026 - 1.mp4",),
            ).fetchone()["id"]
        expected_back = "/library?group=x%C3%A0o+c%C3%BAp+p%E1%BB%93&only_txt=1"
        assert f"/media/{mid}?return_to={quote(expected_back, safe='/')}" in r_combo.text

        r_detail = client.get(f"/media/{mid}", params={"return_to": expected_back})
        assert r_detail.status_code == 200
        assert "Quay lại danh sách đang duyệt" in r_detail.text
        assert "/library?group=x%C3%A0o+c%C3%BAp+p%E1%BB%93&amp;only_txt=1" in r_detail.text

        # 4. Anni group shows 4 clear sub-branches: 10 năm, 20 năm, Team K, Team B
        r_anni = client.get("/library", params={"group": "Anni"})
        assert r_anni.status_code == 200
        for label in ("10 năm", "20 năm", "Team K", "Team B"):
            assert label in r_anni.text

        # Filtering specifically to 20 năm excludes 10 năm clip
        r_anni20 = client.get("/library", params={"group": "Anni", "dir": "Anni/AKB 20 anni"})
        assert r_anni20.status_code == 200
        assert "kỉ niệm 20 năm" in r_anni20.text
        assert "kỉ niệm 10 năm ở Theater" not in r_anni20.text

        # 5. Home page collection card is labeled "Kỷ niệm" (not misleadingly "Kỷ niệm 20 năm")
        home = client.get("/")
        assert home.status_code == 200
        assert ">Kỷ niệm<" in home.text
        assert ">Kỷ niệm 20 năm<" not in home.text
