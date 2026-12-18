from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppConfig
from app.db import get_db
from app.main import create_app
from app.scanner import scan_library
from app.seed import seed_initial_posts


def test_unified_search_across_posts_media_documents_notes_and_drafts(
    app_config: AppConfig, synthetic_vault: Path
):
    # Add PDF, Word, second Excel, and a clip mentioning Aitakatta in TXT
    m_dir = synthetic_vault / "m"
    m_dir.mkdir(exist_ok=True)
    (m_dir / "Akb48-Aitakatta.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")

    bl_dir = synthetic_vault / "bên lề"
    bl_dir.mkdir(exist_ok=True)
    (bl_dir / "AKBINGO.xlsx").write_bytes(b"excel-ben-le")
    (bl_dir / "🍀 Lịch Takamina 🍀.docx").write_bytes(b"word-takamina")

    (synthetic_vault / "lần đầu cải tổ.mp4").write_bytes(b"0000ftypmp42" + b"R" * 1024)
    (synthetic_vault / "lần đầu cải tổ.txt").write_text("Bài hát Aitakatta được nhắc tới ở đây.", encoding="utf-8")

    scan_library(app_config)
    with get_db(app_config.db_path) as conn:
        seed_initial_posts(conn)

    app = create_app(config=app_config, auto_init_scan=False)
    with TestClient(app) as client:
        # 1. Aitakatta: PDF prominent in Tài liệu + clip in Clip & ảnh
        r_aita = client.get("/search", params={"q": "Aitakatta"})
        assert r_aita.status_code == 200
        assert "Akb48-Aitakatta" in r_aita.text
        assert "Xem nhanh PDF" in r_aita.text
        assert "lần đầu cải tổ" in r_aita.text
        # Documents block appears before media block due to direct filename match
        assert r_aita.text.index("Akb48-Aitakatta") < r_aita.text.index("lần đầu cải tổ")

        # Library search for Aitakatta also nudges user toward the matching PDF in global search
        r_lib_aita = client.get("/library", params={"q": "Aitakatta"})
        assert r_lib_aita.status_code == 200
        assert "1 tài liệu / video dài" in r_lib_aita.text
        assert "/search?q=Aitakatta" in r_lib_aita.text

        # 2. Lịch Takamina -> finds Word document
        r_lich = client.get("/search", params={"q": "Lịch Takamina"})
        assert r_lich.status_code == 200
        assert "🍀 Lịch Takamina 🍀" in r_lich.text

        # 3. AKBINGO.xlsx -> finds BOTH root and bên lề workbooks with clear folder context
        r_xlsx = client.get("/search", params={"q": "AKBINGO.xlsx"})
        assert r_xlsx.status_code == 200
        assert "AKBINGO!.xlsx" in r_xlsx.text
        assert "bên lề/AKBINGO.xlsx" in r_xlsx.text
        assert "Thư mục gốc" in r_xlsx.text
        assert "Bên lề" in r_xlsx.text

        # 4. Saitama -> finds oversized long video labeled external player
        r_sai = client.get("/search", params={"q": "Saitama"})
        assert r_sai.status_code == 200
        assert "Huge Saitama Disc 7" in r_sai.text
        assert "Video dài · Mở trình phát ngoài" in r_sai.text

        # 5. Alias ("anh Nam") + Vietnamese đ->d ("dai hoi") work in unified search
        r_nam = client.get("/search", params={"q": "anh Nam"})
        assert r_nam.status_code == 200
        assert "Takahashi Minami" in r_nam.text
        assert "TakaYuu" in r_nam.text
        assert "Dokkiri hỏng đàn" in r_nam.text

        r_dh = client.get("/search", params={"q": "dai hoi"})
        assert r_dh.status_code == 200
        assert "Đại hội thể thao 2015" in r_dh.text

        # 6. Drafts (SayuMai) are NOT mixed into published posts; clearly labeled as Nháp
        r_sayu = client.get("/search", params={"q": "SayuMai"})
        assert r_sayu.status_code == 200
        assert "Bài viết Nhật ký (0)" not in r_sayu.text
        assert "[Nháp] OPV Sự Thật Là Thật — SayuMai" in r_sayu.text

        # 7. Narrow scope empty state explains active filter and offers broadening to whole vault
        r_empty_scope = client.get("/search", params={"q": "Aitakatta", "scope": "posts"})
        assert r_empty_scope.status_code == 200
        assert "Chỉ Bài viết" in r_empty_scope.text
        assert "Mở rộng ra toàn kho" in r_empty_scope.text
