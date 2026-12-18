from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppConfig
from app.db import get_db
from app.main import create_app
from app.scanner import scan_library


def test_documents_pdf_excel_word_long_video_and_missing_state(app_config: AppConfig, synthetic_vault: Path):
    # Populate PDF, second AKBINGO Excel in bên lề, and Word doc
    m_dir = synthetic_vault / "m"
    m_dir.mkdir()
    (m_dir / "Akb48-Aitakatta.pdf").write_bytes(b"%PDF-1.4\n%synthetic pdf\n%%EOF\n")

    bl_dir = synthetic_vault / "bên lề"
    bl_dir.mkdir()
    (bl_dir / "AKBINGO.xlsx").write_bytes(b"excel-ben-le")
    (bl_dir / "🍀 Lịch Takamina 🍀.docx").write_bytes(b"word-takamina")

    scan_library(app_config)
    app = create_app(config=app_config, auto_init_scan=False)

    with TestClient(app) as client:
        # 1. Documents list shows PDF, Excel (both root & bên lề), Word, and collapsible long video
        r_docs = client.get("/documents")
        assert r_docs.status_code == 200
        assert "Akb48-Aitakatta" in r_docs.text
        assert "🍀 Lịch Takamina 🍀" in r_docs.text
        assert "Thư mục gốc" in r_docs.text
        assert "Bên lề" in r_docs.text
        assert "Huge Saitama Disc 7" in r_docs.text

        # Filter by PDF only
        r_pdf_list = client.get("/documents", params={"kind": "pdf"})
        assert r_pdf_list.status_code == 200
        assert "Akb48-Aitakatta" in r_pdf_list.text
        assert "🍀 Lịch Takamina 🍀" not in r_pdf_list.text

        with get_db(app_config.db_path) as conn:
            pdf_id = conn.execute("SELECT id FROM documents WHERE rel_path = ?", ("m/Akb48-Aitakatta.pdf",)).fetchone()["id"]
            excel_root_id = conn.execute("SELECT id FROM documents WHERE rel_path = ?", ("AKBINGO!.xlsx",)).fetchone()["id"]
            excel_bl_id = conn.execute("SELECT id FROM documents WHERE rel_path = ?", ("bên lề/AKBINGO.xlsx",)).fetchone()["id"]
            word_id = conn.execute("SELECT id FROM documents WHERE rel_path = ?", ("bên lề/🍀 Lịch Takamina 🍀.docx",)).fetchone()["id"]
            long_vid_id = conn.execute("SELECT id FROM documents WHERE doc_kind = 'long_video'").fetchone()["id"]

        # 2. Inline PDF viewer + HTTP inline headers
        r_pdf_page = client.get(f"/documents/{pdf_id}")
        assert r_pdf_page.status_code == 200
        assert f'src="/documents/{pdf_id}/file"' in r_pdf_page.text
        assert "Mở tệp gốc" in r_pdf_page.text

        r_pdf_file = client.get(f"/documents/{pdf_id}/file")
        assert r_pdf_file.status_code == 200
        assert r_pdf_file.headers["content-type"] == "application/pdf"
        assert r_pdf_file.headers["content-disposition"].startswith("inline;")
        assert r_pdf_file.content.startswith(b"%PDF-1.4")

        # 3. Two similarly named Excel workbooks open their exact respective files
        open_root = client.post(f"/api/documents/{excel_root_id}/open")
        open_bl = client.post(f"/api/documents/{excel_bl_id}/open")
        assert open_root.status_code == 200
        assert open_bl.status_code == 200
        assert open_root.json()["path"].endswith("AKBINGO!.xlsx")
        assert "bên lề" not in open_root.json()["path"]
        assert "bên lề" in open_bl.json()["path"]

        # Word & long video open/reveal endpoints work cleanly
        assert client.post(f"/api/documents/{word_id}/open").status_code == 200
        assert client.post(f"/api/documents/{long_vid_id}/open").status_code == 200
        assert client.post(f"/api/documents/{long_vid_id}/reveal").status_code == 200

        # 4. Notes tab displays root 1 - note.txt cleanly
        r_notes = client.get("/notes")
        assert r_notes.status_code == 200
        assert "1 - note.txt" in r_notes.text
        assert "Ghi chú lưu từ tệp" in r_notes.text

        # 5. Missing document state preserves page & return_to context and blocks open with 404
        (bl_dir / "🍀 Lịch Takamina 🍀.docx").unlink()
        scan_library(app_config)

        r_missing = client.get(f"/documents/{word_id}", params={"return_to": "/documents?kind=word"})
        assert r_missing.status_code == 200
        assert "Tệp nguồn hiện tạm thiếu" in r_missing.text
        assert "/documents?kind=word" in r_missing.text
        assert client.post(f"/api/documents/{word_id}/open").status_code == 404
