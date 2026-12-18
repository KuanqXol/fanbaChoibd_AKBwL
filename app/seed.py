from __future__ import annotations

import sqlite3
import unicodedata

from app.services import save_post


def _find_media_by_rel(conn: sqlite3.Connection, rel_path: str) -> dict | None:
    norm = unicodedata.normalize("NFC", rel_path.replace("\\", "/"))
    row = conn.execute("SELECT * FROM media WHERE rel_path = ?", (norm,)).fetchone()
    return dict(row) if row else None


def _seed_exists_or_edited(conn: sqlite3.Connection, seed_key: str) -> tuple[bool, int | None]:
    row = conn.execute(
        "SELECT id, user_edited FROM posts WHERE seed_key = ?", (seed_key,)
    ).fetchone()
    if not row:
        return False, None
    return True, int(row["id"])


def seed_initial_posts(conn: sqlite3.Connection) -> dict[str, int]:
    """
    Idempotently seed curated sample posts from real files already scanned in the vault.
    NEVER overwrites any post that already exists or was edited by the user.
    """
    created = 0
    skipped = 0

    has_any_pinned = (
        conn.execute("SELECT COUNT(*) FROM posts WHERE is_pinned = 1").fetchone()[0] > 0
    )

    # 1. Sinh nhật Mayuyu 2026 — multi-clip (4 ordered videos + Choibd.jpg) — Pinned with real landscape cover!
    seed_key = "seed:sinh-nhat-mayuyu-2026"
    exists, _ = _seed_exists_or_edited(conn, seed_key)
    if exists:
        skipped += 1
    else:
        bday_paths = [
            "xào cúp pồ/Mayuki/sinh nhật/Mayuyu - 2026 - 1.mp4",
            "xào cúp pồ/Mayuki/sinh nhật/Mayuyu - 2026 - 2.mp4",
            "xào cúp pồ/Mayuki/sinh nhật/Mayuyu - 2026 - 3.mp4",
            "xào cúp pồ/Mayuki/sinh nhật/Mayuyu - 2026 - 4.mp4",
            "xào cúp pồ/Mayuki/sinh nhật/Choibd.jpg",
        ]
        found = [m for p in bday_paths if (m := _find_media_by_rel(conn, p)) is not None]
        if len(found) >= 2:
            entries = []
            source_files = []
            cover_id = None
            for m in found:
                if m["media_type"] == "image":
                    cover_id = m["id"]
                if m["paired_txt_rel_path"]:
                    source_files.append(m["paired_txt_rel_path"])
                entries.append(
                    {
                        "media_id": m["id"],
                        "caption": m["txt_content"],
                        "source_txt_rel_path": m["paired_txt_rel_path"] or "",
                    }
                )
            save_post(
                conn,
                post_id=None,
                seed_key=seed_key,
                title="Sinh nhật Mayuyu 2026 — bốn đoạn ký ức và một tấm ảnh",
                summary="Gom trọn 4 clip sinh nhật Mayuyu theo thứ tự kèm ảnh Choibd.jpg và toàn bộ ghi chú lưu từ thư mục Mayuki/sinh nhật.",
                body="Cụm lưu niệm dịp sinh nhật Watanabe Mayu (26/03/2026), gom bốn clip ngắn theo thứ tự từ 1 đến 4 cùng tấm ảnh kỷ niệm. Bạn có thể chuyển qua lại giữa từng đoạn ngay bên trên hoặc tìm lẻ từng clip trong Thư viện.",
                saved_notes="",
                saved_notes_label="Ghi chú lưu từ tệp",
                source_credit="Ghi chú lưu từ tệp (thư mục Mayuki/sinh nhật)",
                source_files=source_files,
                collection_label="Mayuki · Sinh nhật",
                tags_text="Mayuyu, Watanabe Mayu, Mayuki, Yukirin, sinh nhật",
                cover_media_id=cover_id,
                status="published",
                is_pinned=not has_any_pinned,
                event_date="2026-03-26",
                media_entries=entries,
                user_edited=False,
            )
            has_any_pinned = True
            created += 1

    # 2. Mayuyu và Ditto — long-form essay + VP9 video + verbatim TXT
    seed_key = "seed:mayuyu-va-ditto"
    exists, _ = _seed_exists_or_edited(conn, seed_key)
    if exists:
        skipped += 1
    else:
        m = _find_media_by_rel(conn, "Mayuyu và Ditto.mp4")
        if m:
            save_post(
                conn,
                post_id=None,
                seed_key=seed_key,
                title="Mayuyu và Ditto",
                summary="Một bài lưu về Watanabe Mayu và những liên tưởng khi xem Ditto.",
                body="Một bài lưu dài rất đáng đọc chậm cùng clip. Toàn bộ các đoạn bình luận gốc được giữ nguyên văn ở phần Ghi chú lưu từ tệp bên dưới.",
                saved_notes=m["txt_content"],
                saved_notes_label="Ghi chú lưu từ tệp",
                source_credit="Ghi chú lưu từ tệp",
                source_files=[m["paired_txt_rel_path"]] if m["paired_txt_rel_path"] else [],
                collection_label=m["collection_label"],
                tags_text="Mayuyu, Watanabe Mayu, Ditto, bài dài",
                cover_media_id=m["id"],
                status="published",
                is_pinned=not has_any_pinned,
                event_date="",
                media_entries=[
                    {
                        "media_id": m["id"],
                        "caption": "",
                        "source_txt_rel_path": m["paired_txt_rel_path"] or "",
                    }
                ],
                user_edited=False,
            )
            has_any_pinned = True
            created += 1

    # 3. 3 trụ cột tinh thần — video + long-form TXT
    seed_key = "seed:3-tru-cot-tinh-than"
    exists, _ = _seed_exists_or_edited(conn, seed_key)
    if exists:
        skipped += 1
    else:
        m = _find_media_by_rel(conn, "3 trụ cột tinh thần.mp4")
        if m:
            save_post(
                conn,
                post_id=None,
                seed_key=seed_key,
                title="3 trụ cột tinh thần",
                summary="Về Center tuyệt đối và những người gánh vác ánh sáng của AKB48 — bài lưu dài kèm clip.",
                body="",
                saved_notes=m["txt_content"],
                saved_notes_label="Ghi chú lưu từ tệp",
                source_credit="Ghi chú lưu từ tệp",
                source_files=[m["paired_txt_rel_path"]] if m["paired_txt_rel_path"] else [],
                collection_label=m["collection_label"],
                tags_text="Acchan, Maeda Atsuko, Takamina, Oshima Yuko, Center",
                cover_media_id=m["id"],
                status="published",
                is_pinned=False,
                event_date="",
                media_entries=[
                    {
                        "media_id": m["id"],
                        "caption": "",
                        "source_txt_rel_path": m["paired_txt_rel_path"] or "",
                    }
                ],
                user_edited=False,
            )
            created += 1

    # 4. TakaYuu - cặp đôi 3 mét — short post
    seed_key = "seed:takayuu-cap-doi-3-met"
    exists, _ = _seed_exists_or_edited(conn, seed_key)
    if exists:
        skipped += 1
    else:
        m = _find_media_by_rel(conn, "TakaYuu - cặp đôi 3 mét.mp4")
        if m:
            save_post(
                conn,
                post_id=None,
                seed_key=seed_key,
                title="TakaYuu — cặp đôi 3 mét",
                summary="Một khoảnh khắc ngắn của Takamina và Oshima Yuko.",
                body="",
                saved_notes=m["txt_content"],
                saved_notes_label="Ghi chú lưu từ tệp",
                source_credit="Ghi chú lưu từ tệp",
                source_files=[m["paired_txt_rel_path"]] if m["paired_txt_rel_path"] else [],
                collection_label=m["collection_label"],
                tags_text="TakaYuu, Takamina, anh Nam, Du Côn, Oshima Yuko",
                cover_media_id=m["id"],
                status="published",
                is_pinned=False,
                event_date="",
                media_entries=[
                    {
                        "media_id": m["id"],
                        "caption": "",
                        "source_txt_rel_path": m["paired_txt_rel_path"] or "",
                    }
                ],
                user_edited=False,
            )
            created += 1

    # 5. Dokkiri hỏng đàn — verifies case-insensitive TXT pairing in akbingo/
    seed_key = "seed:dokkiri-hong-dan"
    exists, _ = _seed_exists_or_edited(conn, seed_key)
    if exists:
        skipped += 1
    else:
        m = _find_media_by_rel(conn, "akbingo/Dokkiri hỏng đàn.mp4")
        if m:
            save_post(
                conn,
                post_id=None,
                seed_key=seed_key,
                title="Dokkiri hỏng đàn",
                summary="Cú lọt hố Tổng lùn kinh điển từ AKBINGO! (tự động ghép TXT lệch hoa/thường).",
                body="",
                saved_notes=m["txt_content"],
                saved_notes_label="Ghi chú lưu từ tệp",
                source_credit="Ghi chú lưu từ tệp",
                source_files=[m["paired_txt_rel_path"]] if m["paired_txt_rel_path"] else [],
                collection_label=m["collection_label"],
                tags_text="AKBINGO!, Takamina, anh Nam, Tổng lùn, Dokkiri",
                cover_media_id=m["id"],
                status="published",
                is_pinned=False,
                event_date="",
                media_entries=[
                    {
                        "media_id": m["id"],
                        "caption": "",
                        "source_txt_rel_path": m["paired_txt_rel_path"] or "",
                    }
                ],
                user_edited=False,
            )
            created += 1

    # 6. Draft sample: OPV Sự Thật Là Thật - SayuMai (demonstrates manual TXT link + Draft state)
    seed_key = "seed:sayumai-su-that-la-that"
    exists, _ = _seed_exists_or_edited(conn, seed_key)
    if exists:
        skipped += 1
    else:
        m = _find_media_by_rel(conn, "xào cúp pồ/SayuMai/OPV Sự Thật Là Thật - SayuMai.mp4")
        if m:
            save_post(
                conn,
                post_id=None,
                seed_key=seed_key,
                title="OPV Sự Thật Là Thật — SayuMai",
                summary="Bản nháp minh họa liên kết TXT thủ công (New Text Document.txt).",
                body="",
                saved_notes=m["txt_content"],
                saved_notes_label="Ghi chú lưu từ tệp",
                source_credit="Ghi chú lưu từ tệp",
                source_files=[m["paired_txt_rel_path"]] if m["paired_txt_rel_path"] else [],
                collection_label=m["collection_label"],
                tags_text="SayuMai, Shiraishi Mai, Matsumura Sayuri, OPV",
                cover_media_id=m["id"],
                status="draft",
                is_pinned=False,
                event_date="",
                media_entries=[
                    {
                        "media_id": m["id"],
                        "caption": "",
                        "source_txt_rel_path": m["paired_txt_rel_path"] or "",
                    }
                ],
                user_edited=False,
            )
            created += 1

    return {"created": created, "skipped": skipped}
