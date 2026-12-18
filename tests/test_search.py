from __future__ import annotations

from app.config import AppConfig
from app.db import get_db
from app.scanner import scan_library
from app.services import search_media
from app.text_utils import normalize_vn


def test_vietnamese_normalization_handles_d_stroke():
    assert normalize_vn("Đại hội thể thao 2015") == "dai hoi the thao 2015"
    assert normalize_vn("đại hội") == "dai hoi"
    assert normalize_vn("lần đầu cải tổ") == "lan dau cai to"


def test_search_vietnamese_and_aliases(app_config: AppConfig):
    scan_library(app_config)

    with get_db(app_config.db_path) as conn:
        # 1. Accentless đ -> d search: "dai hoi" finds "Đại hội thể thao 2015.mp4"
        items_dh, _ = search_media(conn, q="dai hoi")
        rels_dh = [m["rel_path"] for m in items_dh]
        assert "Đại hội thể thao 2015.mp4" in rels_dh

        # 2. Alias group consistency: "anh Nam", "Takamina", "Takahashi Minami" return same group
        res_anh_nam, aliases_1 = search_media(conn, q="anh Nam")
        res_takamina, aliases_2 = search_media(conn, q="Takamina")
        res_full, aliases_3 = search_media(conn, q="Takahashi Minami")

        ids_1 = {m["rel_path"] for m in res_anh_nam}
        ids_2 = {m["rel_path"] for m in res_takamina}
        ids_3 = {m["rel_path"] for m in res_full}

        assert "Takahashi Minami" in aliases_1
        assert "Takahashi Minami" in aliases_2
        assert "Takahashi Minami" in aliases_3
        assert ids_1 == ids_2 == ids_3
        assert "TakaYuu - cặp đôi 3 mét.mp4" in ids_1
        assert "akbingo/Dokkiri hỏng đàn.mp4" in ids_1

        # 3. "Du Côn" expands to Oshima Yuko / Du Côn
        res_du_con, aliases_dc = search_media(conn, q="Du Côn")
        assert "Oshima Yuko" in aliases_dc
        assert "TakaYuu - cặp đôi 3 mét.mp4" in {m["rel_path"] for m in res_du_con}
