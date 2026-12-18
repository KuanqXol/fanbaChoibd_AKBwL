from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

from app.config import AppConfig
from app.db import utc_now_iso
from app.scanner import _read_txt_safely, _recompute_media_search_text
from app.text_utils import (
    build_search_blob,
    collection_group_for,
    collection_label_for,
    normalize_vn,
    slugify,
    split_tags,
)


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_last_scan_info(conn: sqlite3.Connection) -> tuple[dict | None, str]:
    raw = get_setting(conn, "last_scan_summary", "")
    err = get_setting(conn, "last_scan_error", "")
    summary = None
    if raw:
        try:
            summary = json.loads(raw)
        except json.JSONDecodeError:
            summary = None
    return summary, err


def get_alias_groups(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT canonical_name, alias, canonical_norm, alias_norm, source_note FROM aliases ORDER BY canonical_name, id"
    ).fetchall()
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        cn = r["canonical_name"]
        if cn not in groups:
            groups[cn] = {
                "canonical_name": cn,
                "canonical_norm": r["canonical_norm"],
                "aliases": [],
                "norms": set([r["canonical_norm"]]),
                "source_note": r["source_note"],
            }
        groups[cn]["aliases"].append(r["alias"])
        groups[cn]["norms"].add(r["alias_norm"])
    return list(groups.values())


def expand_query_with_aliases(conn: sqlite3.Connection, query: str) -> tuple[str, list[set[str]], list[str]]:
    """
    Normalize query and detect alias matches.
    Returns (q_norm, alias_term_sets, matched_canonical_names).
    """
    q_norm = normalize_vn(query)
    if not q_norm:
        return "", [], []

    groups = get_alias_groups(conn)
    matched_sets: list[set[str]] = []
    matched_names: list[str] = []

    for g in groups:
        hit = False
        for term in g["norms"]:
            if not term:
                continue
            if term == q_norm:
                hit = True
                break
            # Word-boundary match inside query for multi-word or >=3-char alias
            if len(term) >= 3 and re.search(rf"(?:^|\s){re.escape(term)}(?:\s|$)", q_norm):
                hit = True
                break
        if hit:
            matched_sets.append(set(g["norms"]))
            matched_names.append(g["canonical_name"])

    return q_norm, matched_sets, matched_names


def _contains_term(haystack_norm: str, term: str) -> bool:
    if not haystack_norm or not term:
        return False
    if len(term) <= 3:
        return bool(re.search(rf"(?:^|\s){re.escape(term)}(?:\s|$)", haystack_norm))
    return term in haystack_norm


def _score_search_match(
    q_norm: str,
    alias_sets: list[set[str]],
    title_norm: str,
    tags_norm: str,
    filename_norm: str,
    collection_norm: str,
    full_blob: str,
) -> int:
    if not q_norm:
        return 1

    # Check whether the entire query is an exact alias/canonical phrase (e.g. "anh nam", "du con", "takamina")
    is_exact_alias_query = any(q_norm in aset for aset in alias_sets)

    score = 0
    # 1. Direct full-phrase match
    if _contains_term(title_norm, q_norm):
        score += 110
    if _contains_term(tags_norm, q_norm):
        score += 90
    if _contains_term(filename_norm, q_norm):
        score += 70
    if _contains_term(collection_norm, q_norm):
        score += 50
    if _contains_term(full_blob, q_norm):
        score += 35

    # 2. Token-level AND match for non-alias multi-word queries (e.g. "acchan sae", "mayuyu 2026")
    # Skipped for exact multi-word aliases like "anh nam" so "ảnh ... năm" doesn't false-match "anh Nam"
    tokens = [t for t in q_norm.split(" ") if t]
    if not is_exact_alias_query and len(tokens) > 1 and all(_contains_term(full_blob, t) for t in tokens):
        score += 20
        if all(_contains_term(title_norm, t) for t in tokens):
            score += 35

    # 3. Alias group expansion match (e.g. "anh Nam" <-> "Takamina" <-> "Takahashi Minami")
    for aset in alias_sets:
        best_alias_score = 0
        for term in aset:
            if _contains_term(title_norm, term):
                best_alias_score = max(best_alias_score, 85)
            elif _contains_term(tags_norm, term):
                best_alias_score = max(best_alias_score, 75)
            elif _contains_term(filename_norm, term):
                best_alias_score = max(best_alias_score, 55)
            elif _contains_term(collection_norm, term):
                best_alias_score = max(best_alias_score, 45)
            elif _contains_term(full_blob, term):
                best_alias_score = max(best_alias_score, 30)
        score += best_alias_score

    return score


def search_media(
    conn: sqlite3.Connection,
    q: str = "",
    group: str = "",
    dir_prefix: str = "",
    media_type: str = "",
    only_new: bool = False,
    only_with_txt: bool = False,
    only_missing: bool = False,
    only_favorite: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    clauses: list[str] = []
    params: list[Any] = []

    if group:
        clauses.append("collection_group = ?")
        params.append(group)
    if dir_prefix:
        norm_prefix = unicodedata.normalize("NFC", dir_prefix.replace("\\", "/").strip("/"))
        clauses.append("(dir_rel = ? OR dir_rel LIKE ?)")
        params.extend([norm_prefix, f"{norm_prefix}/%"])
    if media_type in ("video", "image"):
        clauses.append("media_type = ?")
        params.append(media_type)
    if only_new:
        scan_seq = int(get_setting(conn, "scan_seq", "1") or "1")
        clauses.append("first_seen_scan = ?")
        params.append(scan_seq)
    if only_with_txt:
        clauses.append("paired_txt_rel_path IS NOT NULL AND paired_txt_rel_path != ''")
    if only_missing:
        clauses.append("is_missing = 1")
    else:
        # Show available media by default unless searching specifically or viewing missing
        pass
    if only_favorite:
        clauses.append("is_favorite = 1")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_sql = (
        "ORDER BY m.is_missing ASC, m.mtime_ns DESC, m.id DESC"
        if only_new
        else (
            "ORDER BY m.is_missing ASC, "
            "CASE WHEN m.poster_source != '' OR m.media_type = 'image' THEN 0 ELSE 1 END, "
            "m.mtime_ns DESC, m.id DESC"
        )
    )
    rows = conn.execute(
        f"""
        SELECT m.*,
               (SELECT COUNT(*) FROM post_media pm WHERE pm.media_id = m.id) AS post_count
        FROM media m
        {where_sql}
        {order_sql}
        """,
        params,
    ).fetchall()

    items = [dict(r) for r in rows]
    q_norm, alias_sets, matched_names = expand_query_with_aliases(conn, q)
    if not q_norm:
        return items, []

    scored: list[tuple[int, dict[str, Any]]] = []
    for item in items:
        s = _score_search_match(
            q_norm=q_norm,
            alias_sets=alias_sets,
            title_norm=normalize_vn(item["display_title"]),
            tags_norm=normalize_vn(item["tags_text"]),
            filename_norm=normalize_vn(item["filename"]),
            collection_norm=normalize_vn(item["collection_label"]),
            full_blob=item["search_text"] or normalize_vn(item["display_title"]),
        )
        if s > 0:
            item["_score"] = s
            scored.append((s, item))

    scored.sort(key=lambda pair: (-pair[0], pair[1]["is_missing"], -pair[1]["mtime_ns"]))
    return [pair[1] for pair in scored], matched_names


def search_posts(
    conn: sqlite3.Connection,
    q: str = "",
    status: str | None = "published",
    collection: str = "",
    tag: str = "",
    only_favorite: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    clauses: list[str] = []
    params: list[Any] = []

    if status in ("published", "draft"):
        clauses.append("p.status = ?")
        params.append(status)
    if collection:
        clauses.append("p.collection_label = ?")
        params.append(collection)
    if only_favorite:
        clauses.append("p.is_favorite = 1")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT p.*
        FROM posts p
        {where_sql}
        ORDER BY p.is_pinned DESC, COALESCE(p.published_at, p.updated_at) DESC, p.id DESC
        """,
        params,
    ).fetchall()

    posts = [enrich_post(conn, dict(r)) for r in rows]

    if tag:
        tag_norm = normalize_vn(tag)
        posts = [
            p for p in posts if any(normalize_vn(t) == tag_norm for t in p["tags"])
        ]

    q_norm, alias_sets, matched_names = expand_query_with_aliases(conn, q)
    if not q_norm:
        return posts, []

    scored: list[tuple[int, dict[str, Any]]] = []
    for post in posts:
        media_names = " ".join(
            f"{m['display_title']} {m['filename']} {m['caption']}" for m in post["media_items"]
        )
        full_blob = build_search_blob(
            [
                post["search_text"],
                media_names,
            ]
        )
        s = _score_search_match(
            q_norm=q_norm,
            alias_sets=alias_sets,
            title_norm=normalize_vn(post["title"]),
            tags_norm=normalize_vn(post["tags_text"]),
            filename_norm=normalize_vn(media_names),
            collection_norm=normalize_vn(post["collection_label"]),
            full_blob=full_blob,
        )
        if s > 0:
            post["_score"] = s
            scored.append((s, post))

    scored.sort(key=lambda pair: (-pair[0], -pair[1]["is_pinned"], -pair[1]["id"]))
    return [pair[1] for pair in scored], matched_names


def enrich_post(conn: sqlite3.Connection, post: dict[str, Any]) -> dict[str, Any]:
    media_rows = conn.execute(
        """
        SELECT pm.id AS link_id, pm.sort_order, pm.caption, pm.source_txt_rel_path,
               m.*
        FROM post_media pm
        JOIN media m ON m.id = pm.media_id
        WHERE pm.post_id = ?
        ORDER BY pm.sort_order ASC, pm.id ASC
        """,
        (post["id"],),
    ).fetchall()
    media_items = [dict(r) for r in media_rows]
    post["media_items"] = media_items
    post["tags"] = split_tags(post.get("tags_text"))
    try:
        post["source_files"] = json.loads(post.get("source_files_json") or "[]")
    except json.JSONDecodeError:
        post["source_files"] = []

    cover_media = None
    if post.get("cover_media_id"):
        row = conn.execute("SELECT * FROM media WHERE id = ?", (post["cover_media_id"],)).fetchone()
        if row:
            cover_media = dict(row)
    if cover_media is None:
        # Prefer first attached image, otherwise first attached media
        for item in media_items:
            if item["media_type"] == "image" and not item["is_missing"]:
                cover_media = item
                break
        if cover_media is None and media_items:
            cover_media = media_items[0]

    post["cover_media"] = cover_media
    post["video_count"] = sum(1 for m in media_items if m["media_type"] == "video")
    post["image_count"] = sum(1 for m in media_items if m["media_type"] == "image")
    post["has_missing_media"] = any(m["is_missing"] for m in media_items)
    return post


def get_post_by_id(conn: sqlite3.Connection, post_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not row:
        return None
    return enrich_post(conn, dict(row))


def get_media_by_id(conn: sqlite3.Connection, media_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["tags"] = split_tags(item.get("tags_text"))
    try:
        item["txt_candidates"] = json.loads(item.get("txt_candidates_json") or "[]")
    except json.JSONDecodeError:
        item["txt_candidates"] = []
    linked_posts = conn.execute(
        """
        SELECT p.id, p.title, p.status, p.published_at, p.created_at
        FROM post_media pm
        JOIN posts p ON p.id = pm.post_id
        WHERE pm.media_id = ?
        ORDER BY p.id DESC
        """,
        (media_id,),
    ).fetchall()
    item["linked_posts"] = [dict(r) for r in linked_posts]
    return item


def _unique_slug(conn: sqlite3.Connection, title: str, exclude_post_id: int | None = None) -> str:
    base = slugify(title)
    candidate = base
    idx = 2
    while True:
        row = conn.execute("SELECT id FROM posts WHERE slug = ?", (candidate,)).fetchone()
        if not row or (exclude_post_id is not None and row["id"] == exclude_post_id):
            return candidate
        candidate = f"{base}-{idx}"
        idx += 1


def recompute_post_search_text(conn: sqlite3.Connection, post_id: int) -> None:
    post = get_post_by_id(conn, post_id)
    if not post:
        return
    media_parts = [
        f"{m['display_title']} {m['filename']} {m['caption']} {m['txt_content']}"
        for m in post["media_items"]
    ]
    blob = build_search_blob(
        [
            post["title"],
            post["summary"],
            post["body"],
            post["saved_notes"],
            post["source_credit"],
            post["collection_label"],
            post["tags_text"],
            post["event_date"],
            *media_parts,
        ]
    )
    conn.execute("UPDATE posts SET search_text = ? WHERE id = ?", (blob, post_id))


def save_post(
    conn: sqlite3.Connection,
    *,
    post_id: int | None,
    title: str,
    summary: str = "",
    body: str = "",
    saved_notes: str = "",
    saved_notes_label: str = "Ghi chú lưu từ tệp",
    source_credit: str = "",
    source_files: list[str] | None = None,
    collection_label: str = "",
    tags_text: str = "",
    cover_media_id: int | None = None,
    status: str = "draft",
    is_pinned: bool = False,
    event_date: str = "",
    media_entries: list[dict[str, Any]] | None = None,
    user_edited: bool = True,
    seed_key: str | None = None,
) -> int:
    now_iso = utc_now_iso()
    clean_title = title.strip() or "Bài viết chưa đặt tên"
    clean_status = "published" if status == "published" else "draft"
    clean_label = saved_notes_label.strip() or "Ghi chú lưu từ tệp"
    src_files_json = json.dumps(source_files or [], ensure_ascii=False)

    if is_pinned and clean_status == "published":
        conn.execute("UPDATE posts SET is_pinned = 0 WHERE is_pinned = 1")

    if post_id is None:
        slug = _unique_slug(conn, clean_title)
        published_at = now_iso if clean_status == "published" else None
        cur = conn.execute(
            """
            INSERT INTO posts (
                slug, seed_key, title, summary, body,
                saved_notes, saved_notes_label, source_credit, source_files_json,
                collection_label, tags_text, cover_media_id,
                status, is_pinned, is_favorite, event_date,
                published_at, created_at, updated_at, user_edited, search_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, '')
            """,
            (
                slug,
                seed_key,
                clean_title,
                summary.strip(),
                body.strip(),
                saved_notes.strip(),
                clean_label,
                source_credit.strip(),
                src_files_json,
                collection_label.strip(),
                tags_text.strip(),
                cover_media_id,
                clean_status,
                1 if (is_pinned and clean_status == "published") else 0,
                event_date.strip(),
                published_at,
                now_iso,
                now_iso,
                1 if user_edited else 0,
            ),
        )
        post_id = int(cur.lastrowid)
    else:
        existing = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not existing:
            raise ValueError(f"Không tìm thấy bài viết #{post_id}")
        published_at = existing["published_at"]
        if clean_status == "published" and not published_at:
            published_at = now_iso
        slug = _unique_slug(conn, clean_title, exclude_post_id=post_id)
        conn.execute(
            """
            UPDATE posts SET
                slug = ?, title = ?, summary = ?, body = ?,
                saved_notes = ?, saved_notes_label = ?, source_credit = ?, source_files_json = ?,
                collection_label = ?, tags_text = ?, cover_media_id = ?,
                status = ?, is_pinned = ?, event_date = ?,
                published_at = ?, updated_at = ?, user_edited = ?
            WHERE id = ?
            """,
            (
                slug,
                clean_title,
                summary.strip(),
                body.strip(),
                saved_notes.strip(),
                clean_label,
                source_credit.strip(),
                src_files_json,
                collection_label.strip(),
                tags_text.strip(),
                cover_media_id,
                clean_status,
                1 if (is_pinned and clean_status == "published") else 0,
                event_date.strip(),
                published_at,
                now_iso,
                1 if user_edited else existing["user_edited"],
                post_id,
            ),
        )

    if media_entries is not None:
        conn.execute("DELETE FROM post_media WHERE post_id = ?", (post_id,))
        for idx, entry in enumerate(media_entries):
            mid = int(entry["media_id"])
            cap = str(entry.get("caption") or "").strip()
            stxt = str(entry.get("source_txt_rel_path") or "").strip()
            conn.execute(
                """
                INSERT INTO post_media (post_id, media_id, sort_order, caption, source_txt_rel_path)
                VALUES (?, ?, ?, ?, ?)
                """,
                (post_id, mid, idx, cap, stxt),
            )

    recompute_post_search_text(conn, post_id)
    return post_id


def update_media_metadata(
    conn: sqlite3.Connection,
    media_id: int,
    display_title: str,
    user_note: str,
    tags_text: str,
) -> None:
    row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    if not row:
        raise ValueError(f"Không tìm thấy media #{media_id}")
    new_title = display_title.strip() or row["display_title"]
    title_edited = 1 if (row["title_edited"] or new_title != row["display_title"]) else 0
    search_text = _recompute_media_search_text(
        new_title,
        row["filename"],
        row["collection_label"],
        row["source_caption"],
        row["txt_content"],
        user_note.strip(),
        tags_text.strip(),
    )
    conn.execute(
        """
        UPDATE media
        SET display_title = ?, title_edited = ?, user_note = ?, tags_text = ?, search_text = ?
        WHERE id = ?
        """,
        (new_title, title_edited, user_note.strip(), tags_text.strip(), search_text, media_id),
    )
    # Refresh search_text of linked posts
    for pr in conn.execute("SELECT DISTINCT post_id FROM post_media WHERE media_id = ?", (media_id,)):
        recompute_post_search_text(conn, pr["post_id"])


def set_manual_txt_link(
    conn: sqlite3.Connection,
    config: AppConfig,
    media_id: int,
    txt_rel_path: str,
) -> None:
    row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    if not row:
        raise ValueError(f"Không tìm thấy media #{media_id}")

    norm_txt = unicodedata.normalize("NFC", txt_rel_path.replace("\\", "/").strip().lstrip("/"))
    if not norm_txt:
        # Clear manual link
        conn.execute("DELETE FROM manual_txt_links WHERE media_id = ?", (media_id,))
        cleared = set(json.loads(get_setting(conn, "known_manual_cleared", "[]") or "[]"))
        cleared.add(row["rel_path"])
        set_setting(conn, "known_manual_cleared", json.dumps(sorted(cleared), ensure_ascii=False))
        conn.execute(
            """
            UPDATE media
            SET paired_txt_rel_path = NULL, txt_match_mode = 'none', txt_content = '', txt_mtime_ns = NULL
            WHERE id = ?
            """,
            (media_id,),
        )
        return

    resolved = (config.source_dir / norm_txt).resolve()
    root_resolved = config.source_dir.resolve()
    if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
        raise ValueError(f"Không tìm thấy tệp TXT hợp lệ trong kho: {norm_txt}")

    txt_content = _read_txt_safely(resolved)
    mtime_ns = int(resolved.stat().st_mtime_ns)
    now_iso = utc_now_iso()

    conn.execute(
        """
        INSERT INTO manual_txt_links (media_id, txt_rel_path, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT(media_id) DO UPDATE SET txt_rel_path = excluded.txt_rel_path, created_at = excluded.created_at
        """,
        (media_id, norm_txt, now_iso),
    )
    search_text = _recompute_media_search_text(
        row["display_title"],
        row["filename"],
        row["collection_label"],
        row["source_caption"],
        txt_content,
        row["user_note"],
        row["tags_text"],
    )
    conn.execute(
        """
        UPDATE media
        SET paired_txt_rel_path = ?, txt_match_mode = 'manual',
            txt_content = ?, txt_mtime_ns = ?, search_text = ?
        WHERE id = ?
        """,
        (norm_txt, txt_content, mtime_ns, search_text, media_id),
    )


def relink_missing_media(
    conn: sqlite3.Connection,
    config: AppConfig,
    missing_media_id: int,
    *,
    target_media_id: int | None = None,
    new_rel_path: str = "",
) -> dict[str, Any]:
    """
    Relink a missing media record to its renamed/moved file while preserving the original
    media ID, edited title, personal notes, tags, favorites, and all post links.
    """
    orig = conn.execute("SELECT * FROM media WHERE id = ?", (missing_media_id,)).fetchone()
    if not orig:
        raise ValueError(f"Không tìm thấy media #{missing_media_id}")

    if target_media_id is not None:
        if target_media_id == missing_media_id:
            raise ValueError("Không thể tự gắn lại với chính bản ghi này.")
        target = conn.execute("SELECT * FROM media WHERE id = ?", (target_media_id,)).fetchone()
        if not target:
            raise ValueError(f"Không tìm thấy tệp đích #{target_media_id}")

        # Merge post_media links from target into missing_media_id (avoid duplicate in same post)
        target_links = conn.execute(
            "SELECT * FROM post_media WHERE media_id = ?", (target_media_id,)
        ).fetchall()
        for lk in target_links:
            already = conn.execute(
                "SELECT id FROM post_media WHERE post_id = ? AND media_id = ?",
                (lk["post_id"], missing_media_id),
            ).fetchone()
            if not already:
                conn.execute(
                    "UPDATE post_media SET media_id = ? WHERE id = ?",
                    (missing_media_id, lk["id"]),
                )
        conn.execute(
            "UPDATE posts SET cover_media_id = ? WHERE cover_media_id = ?",
            (missing_media_id, target_media_id),
        )

        # Capture file metadata from target before deleting duplicate row
        t_rel = target["rel_path"]
        t_dir = target["dir_rel"]
        t_group = target["collection_group"]
        t_label = target["collection_label"]
        t_fn = target["filename"]
        t_stem = target["stem"]
        t_ext = target["ext"]
        t_type = target["media_type"]
        t_mime = target["mime_type"]
        t_size = target["size_bytes"]
        t_mtime = target["mtime_ns"]
        t_scan = target["last_seen_scan"]
        t_seen = target["last_seen_at"]
        t_txt_rel = orig["paired_txt_rel_path"] or target["paired_txt_rel_path"]
        t_txt_mode = orig["txt_match_mode"] if orig["paired_txt_rel_path"] else target["txt_match_mode"]
        t_txt_content = orig["txt_content"] or target["txt_content"]
        t_txt_mtime = orig["txt_mtime_ns"] or target["txt_mtime_ns"]

        # Remove newly scanned duplicate row so rel_path UNIQUE constraint is freed
        conn.execute("DELETE FROM media WHERE id = ?", (target_media_id,))

        search_text = _recompute_media_search_text(
            orig["display_title"],
            t_fn,
            t_label,
            orig["source_caption"],
            t_txt_content,
            orig["user_note"],
            orig["tags_text"],
        )
        conn.execute(
            """
            UPDATE media SET
                rel_path = ?, dir_rel = ?, collection_group = ?, collection_label = ?,
                filename = ?, stem = ?, ext = ?, media_type = ?, mime_type = ?,
                size_bytes = ?, mtime_ns = ?,
                paired_txt_rel_path = ?, txt_match_mode = ?, txt_content = ?, txt_mtime_ns = ?,
                is_missing = 0, last_seen_scan = ?, last_seen_at = ?, search_text = ?
            WHERE id = ?
            """,
            (
                t_rel, t_dir, t_group, t_label,
                t_fn, t_stem, t_ext, t_type, t_mime,
                t_size, t_mtime,
                t_txt_rel, t_txt_mode, t_txt_content, t_txt_mtime,
                t_scan, t_seen, search_text,
                missing_media_id,
            ),
        )
    else:
        norm_rel = unicodedata.normalize("NFC", new_rel_path.replace("\\", "/").strip().lstrip("/"))
        if not norm_rel:
            raise ValueError("Hãy chọn tệp đích hoặc nhập đường dẫn tương đối.")
        # Check if that rel_path already exists as another media row
        dup = conn.execute(
            "SELECT id FROM media WHERE rel_path = ? AND id != ?",
            (norm_rel, missing_media_id),
        ).fetchone()
        if dup:
            return relink_missing_media(conn, config, missing_media_id, target_media_id=dup["id"])

        resolved = (config.source_dir / norm_rel).resolve()
        if not resolved.is_relative_to(config.source_dir.resolve()) or not resolved.is_file():
            raise ValueError(f"Không tìm thấy tệp trong kho nguồn: {norm_rel}")

        st = resolved.stat()
        dir_rel = "" if "/" not in norm_rel else norm_rel.rsplit("/", 1)[0]
        fn = norm_rel.rsplit("/", 1)[-1]
        stem = Path(fn).stem
        ext = Path(fn).suffix.lower()
        mime = "video/mp4" if ext == ".mp4" else "image/jpeg"
        mtype = "video" if ext == ".mp4" else "image"
        c_label = collection_label_for(dir_rel)
        c_group = collection_group_for(dir_rel)
        search_text = _recompute_media_search_text(
            orig["display_title"],
            fn,
            c_label,
            orig["source_caption"],
            orig["txt_content"],
            orig["user_note"],
            orig["tags_text"],
        )
        conn.execute(
            """
            UPDATE media SET
                rel_path = ?, dir_rel = ?, collection_group = ?, collection_label = ?,
                filename = ?, stem = ?, ext = ?, media_type = ?, mime_type = ?,
                size_bytes = ?, mtime_ns = ?, is_missing = 0, last_seen_at = ?, search_text = ?
            WHERE id = ?
            """,
            (
                norm_rel, dir_rel, c_group, c_label,
                fn, stem, ext, mtype, mime,
                int(st.st_size), int(st.st_mtime_ns), utc_now_iso(), search_text,
                missing_media_id,
            ),
        )

    for pr in conn.execute("SELECT DISTINCT post_id FROM post_media WHERE media_id = ?", (missing_media_id,)):
        recompute_post_search_text(conn, pr["post_id"])

    return get_media_by_id(conn, missing_media_id) or {}


def get_collection_stats(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT collection_group,
               COUNT(*) AS total,
               SUM(CASE WHEN media_type = 'video' THEN 1 ELSE 0 END) AS videos,
               SUM(CASE WHEN media_type = 'image' THEN 1 ELSE 0 END) AS images
        FROM media
        WHERE is_missing = 0
        GROUP BY collection_group
        ORDER BY total DESC
        """
    ).fetchall()
    group_labels = {
        "root": "Góc tổng hợp",
        "xào cúp pồ": "Xào cúp pồ",
        "Anni": "Kỷ niệm",
        "akbingo": "AKBINGO!",
        "Majisuka Gakuen": "Majisuka Gakuen",
        "concert": "Concert",
    }
    return [
        {
            "key": r["collection_group"],
            "label": group_labels.get(r["collection_group"], r["collection_group"]),
            "total": r["total"],
            "videos": r["videos"],
            "images": r["images"],
        }
        for r in rows
    ]


def get_subbranch_stats(conn: sqlite3.Connection, group: str) -> list[dict[str, Any]]:
    """Return readable sub-directory branches inside a top-level collection group (e.g. Anni, xào cúp pồ)."""
    if not group or group == "root":
        return []
    rows = conn.execute(
        """
        SELECT dir_rel, COUNT(*) AS total
        FROM media
        WHERE is_missing = 0 AND collection_group = ? AND dir_rel != ?
        GROUP BY dir_rel
        ORDER BY dir_rel ASC
        """,
        (group, group),
    ).fetchall()
    short_labels = {
        "Anni/AKB 10 anni": "10 năm",
        "Anni/AKB 20 anni": "20 năm",
        "Anni/Team K - 20 anni": "Team K",
        "Anni/Team B - 20 anni": "Team B",
        "xào cúp pồ/Mayuki": "Mayuki",
        "xào cúp pồ/Mayuki/sinh nhật": "Mayuki · Sinh nhật",
        "xào cúp pồ/KojiYuu": "KojiYuu",
        "xào cúp pồ/AtsuMina": "AtsuMina",
        "xào cúp pồ/DoubleMatsui": "DoubleMatsui",
        "xào cúp pồ/SayuMai": "SayuMai",
    }
    return [
        {
            "dir_rel": r["dir_rel"],
            "label": short_labels.get(r["dir_rel"], r["dir_rel"].rsplit("/", 1)[-1]),
            "total": r["total"],
        }
        for r in rows
    ]


def get_featured_collections(
    conn: sqlite3.Connection,
    posters_dir: Path,
    exclude_cover_media_id: int | None = None,
) -> list[dict[str, Any]]:
    """
    Build up to 3 editorial collections for the home page strictly from real vault content.
    Omits any collection that does not have enough real content.
    """
    specs = [
        {
            "key": "mayuki",
            "title": "Mayuki",
            "subtitle": "Những khoảnh khắc, sinh nhật, ghi chú và video dài về Mayuyu & Yukirin.",
            "url": "/collections/mayuki",
            "where": "is_missing = 0 AND (dir_rel = 'xào cúp pồ/Mayuki' OR dir_rel LIKE 'xào cúp pồ/Mayuki/%')",
            "params": (),
            "min_items": 2,
        },
        {
            "key": "akbingo",
            "title": "AKBINGO!",
            "subtitle": "Dokkiri, Muchaburi và những trích đoạn khó quên trên show.",
            "url": "/collections/akbingo",
            "where": "is_missing = 0 AND collection_group = ?",
            "params": ("akbingo",),
            "min_items": 2,
        },
        {
            "key": "anni",
            "title": "Kỷ niệm",
            "subtitle": "Các dấu mốc 10 năm, 20 năm, Team K và Team B của AKB48.",
            "url": "/collections/anni",
            "where": "is_missing = 0 AND collection_group = ?",
            "params": ("Anni",),
            "min_items": 2,
        },
    ]

    result: list[dict[str, Any]] = []
    for sp in specs:
        rows = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT * FROM media
                WHERE {sp['where']}
                ORDER BY
                    CASE WHEN poster_source = 'manual' THEN 0
                         WHEN poster_source = 'auto' THEN 1
                         WHEN media_type = 'image' THEN 2
                         WHEN poster_source = 'legacy' THEN 3
                         ELSE 4 END,
                    CASE WHEN paired_txt_rel_path IS NOT NULL THEN 0 ELSE 1 END,
                    mtime_ns DESC
                """,
                sp["params"],
            ).fetchall()
        ]
        if len(rows) < sp["min_items"]:
            continue

        # Pick best real visual cover (avoid duplicating pinned hero image when possible)
        cover = None
        for r in rows:
            has_img = r["media_type"] == "image" or (posters_dir / f"{r['id']}.jpg").is_file()
            if has_img and r["id"] != exclude_cover_media_id:
                cover = r
                break
        if cover is None:
            for r in rows:
                has_img = r["media_type"] == "image" or (posters_dir / f"{r['id']}.jpg").is_file()
                if has_img:
                    cover = r
                    break
        if cover is None:
            cover = rows[0]

        vids = sum(1 for r in rows if r["media_type"] == "video")
        imgs = sum(1 for r in rows if r["media_type"] == "image")
        parts = []
        if vids:
            parts.append(f"{vids} clip")
        if imgs:
            parts.append(f"{imgs} ảnh")
        result.append(
            {
                "key": sp["key"],
                "title": sp["title"],
                "subtitle": sp["subtitle"],
                "url": sp["url"],
                "count_label": " · ".join(parts),
                "total": len(rows),
                "cover_media": cover,
            }
        )
    return result[:3]


POSTER_ERROR_LABELS: dict[str, str] = {
    "decode_error": "Trình duyệt không giải mã được codec/clip",
    "not_ready": "Tệp tạm chưa sẵn sàng hoặc tải quá thời gian",
    "dark_only": "Chưa chọn được khung hình đủ sáng rõ",
    "save_error": "Lỗi lưu ảnh bìa vào cache",
    "missing_file": "Tệp nguồn hiện tạm thiếu",
}


def get_poster_progress(conn: sqlite3.Connection, posters_dir: Path) -> dict[str, Any]:
    """Compute truthful video poster progress by checking actual cached files on disk."""
    rows = conn.execute(
        """
        SELECT id, display_title, collection_label, rel_path,
               poster_source, poster_status, poster_error, poster_tried_at
        FROM media
        WHERE media_type = 'video' AND is_missing = 0
        ORDER BY poster_tried_at DESC, id ASC
        """
    ).fetchall()

    total_videos = len(rows)
    ready_videos = 0
    manual_count = 0
    auto_count = 0
    failed_items: list[dict[str, Any]] = []
    pending_count = 0

    for r in rows:
        p = posters_dir / f"{r['id']}.jpg"
        has_valid_file = p.is_file() and p.stat().st_size > 0
        if has_valid_file:
            ready_videos += 1
            if r["poster_source"] == "manual":
                manual_count += 1
            else:
                auto_count += 1
        elif r["poster_status"] == "failed":
            err_code = r["poster_error"] or "decode_error"
            failed_items.append(
                {
                    "id": r["id"],
                    "display_title": r["display_title"],
                    "collection_label": r["collection_label"],
                    "rel_path": r["rel_path"],
                    "poster_error": err_code,
                    "poster_error_label": POSTER_ERROR_LABELS.get(err_code, err_code),
                    "poster_tried_at": r["poster_tried_at"],
                }
            )
        else:
            pending_count += 1

    missing_videos = total_videos - ready_videos
    pct = int(round((ready_videos / total_videos) * 100)) if total_videos > 0 else 100
    return {
        "total_videos": total_videos,
        "ready_videos": ready_videos,
        "missing_videos": missing_videos,
        "pending_videos": pending_count,
        "failed_count": len(failed_items),
        "failed_items": failed_items,
        "manual_count": manual_count,
        "auto_count": auto_count,
        "percent": pct,
    }


def get_poster_candidates(
    conn: sqlite3.Connection,
    posters_dir: Path,
    limit: int = 15,
    mode: str = "pending",
) -> list[dict[str, Any]]:
    """
    Return available video clips lacking a valid poster file on disk.
    mode='pending': prioritizes clips not yet marked failed so error clips never stall subsequent batches.
    mode='failed': returns only clips previously marked failed for explicit retry.
    """
    status_clause = "AND m.poster_status = 'failed'" if mode == "failed" else "AND m.poster_status != 'failed'"
    rows = conn.execute(
        f"""
        SELECT m.*,
               (SELECT COUNT(*) FROM post_media pm WHERE pm.media_id = m.id) AS post_count
        FROM media m
        WHERE m.media_type = 'video' AND m.is_missing = 0 {status_clause}
        ORDER BY
            CASE WHEN (SELECT COUNT(*) FROM post_media pm WHERE pm.media_id = m.id) > 0 THEN 0 ELSE 1 END,
            CASE WHEN m.dir_rel LIKE 'xào cúp pồ/Mayuki%' THEN 1
                 WHEN m.collection_group = 'akbingo' THEN 2
                 WHEN m.collection_group = 'Anni' THEN 3
                 ELSE 4 END,
            CASE WHEN m.paired_txt_rel_path IS NOT NULL THEN 0 ELSE 1 END,
            m.size_bytes ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        p = posters_dir / f"{item['id']}.jpg"
        if p.is_file() and p.stat().st_size > 0:
            continue
        out.append(item)
        if len(out) >= limit:
            break
    return out


def record_poster_failure(
    conn: sqlite3.Connection,
    posters_dir: Path,
    media_id: int,
    *,
    error_code: str,
) -> bool:
    """Record a poster extraction failure ONLY when no valid poster file exists on disk."""
    p = posters_dir / f"{media_id}.jpg"
    if p.is_file() and p.stat().st_size > 0:
        return False
    clean_code = error_code if error_code in POSTER_ERROR_LABELS else "decode_error"
    conn.execute(
        """
        UPDATE media
        SET poster_status = 'failed', poster_error = ?, poster_tried_at = ?
        WHERE id = ?
        """,
        (clean_code, utc_now_iso(), media_id),
    )
    return True


def validate_poster_focus(focus: str | None) -> str:
    allowed = {
        "50% 20%": "50% 20%",
        "50% 25%": "50% 25%",
        "50% 35%": "50% 35%",
        "50% 50%": "50% 50%",
        "50% 75%": "50% 75%",
        "top": "50% 20%",
        "center": "50% 50%",
        "bottom": "50% 75%",
    }
    if not focus:
        return "50% 25%"
    return allowed.get(focus.strip(), "50% 25%")


def update_media_poster_meta(
    conn: sqlite3.Connection,
    media_id: int,
    *,
    source: str,
    focus: str,
) -> int:
    row = conn.execute(
        "SELECT poster_version FROM media WHERE id = ?", (media_id,)
    ).fetchone()
    prev_ver = int(row["poster_version"]) if row else 0
    new_ver = prev_ver + 1
    conn.execute(
        """
        UPDATE media
        SET poster_source = ?, poster_version = ?, poster_focus = ?,
            poster_status = 'ready', poster_error = '', poster_tried_at = ?
        WHERE id = ?
        """,
        (source, new_ver, focus, utc_now_iso(), media_id),
    )
    return new_ver


def search_documents(
    conn: sqlite3.Connection,
    *,
    q: str = "",
    doc_kind: str = "",
    dir_prefix: str = "",
    group: str = "",
    include_long_videos: bool = True,
    include_missing: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    clauses: list[str] = []
    params: list[Any] = []

    if doc_kind in ("pdf", "excel", "word", "long_video"):
        clauses.append("doc_kind = ?")
        params.append(doc_kind)
    elif not include_long_videos:
        clauses.append("doc_kind != 'long_video'")

    if group:
        clauses.append("collection_group = ?")
        params.append(group)
    if dir_prefix:
        norm_prefix = unicodedata.normalize("NFC", dir_prefix.replace("\\", "/").strip("/"))
        clauses.append("(dir_rel = ? OR dir_rel LIKE ?)")
        params.extend([norm_prefix, f"{norm_prefix}/%"])
    if not include_missing:
        clauses.append("is_missing = 0")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT * FROM documents
        {where_sql}
        ORDER BY
            is_missing ASC,
            CASE doc_kind
                WHEN 'pdf' THEN 0
                WHEN 'word' THEN 1
                WHEN 'excel' THEN 2
                WHEN 'long_video' THEN 3
                ELSE 4
            END,
            dir_rel ASC,
            filename ASC
        """,
        params,
    ).fetchall()
    items = [dict(r) for r in rows]

    q_norm, alias_sets, matched_names = expand_query_with_aliases(conn, q)
    if not q_norm:
        return items, []

    scored: list[tuple[int, dict[str, Any]]] = []
    for item in items:
        s = _score_search_match(
            q_norm=q_norm,
            alias_sets=alias_sets,
            title_norm=normalize_vn(item["display_title"]),
            tags_norm=normalize_vn(item["doc_kind"]),
            filename_norm=normalize_vn(item["filename"]),
            collection_norm=normalize_vn(item["collection_label"]),
            full_blob=item["search_text"] or normalize_vn(item["rel_path"]),
        )
        if s > 0:
            item["_score"] = s
            scored.append((s, item))

    scored.sort(key=lambda pair: (-pair[0], pair[1]["is_missing"], pair[1]["filename"]))
    return [pair[1] for pair in scored], matched_names


def get_document_by_id(conn: sqlite3.Connection, doc_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    return dict(row) if row else None


def get_document_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT doc_kind, COUNT(*) AS cnt FROM documents WHERE is_missing = 0 GROUP BY doc_kind"
    ).fetchall()
    counts = {"pdf": 0, "excel": 0, "word": 0, "long_video": 0}
    for r in rows:
        counts[r["doc_kind"]] = int(r["cnt"])
    counts["docs_only"] = counts["pdf"] + counts["excel"] + counts["word"]
    counts["total"] = counts["docs_only"] + counts["long_video"]
    return counts


def list_collection_notes(
    conn: sqlite3.Connection,
    *,
    q: str = "",
    dir_rel: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    clauses = ["is_missing = 0"]
    params: list[Any] = []
    if dir_rel is not None:
        norm = unicodedata.normalize("NFC", dir_rel.replace("\\", "/").strip("/"))
        clauses.append("dir_rel = ?")
        params.append(norm)
    rows = conn.execute(
        f"SELECT * FROM collection_notes WHERE {' AND '.join(clauses)} ORDER BY dir_rel ASC, rel_path ASC",
        params,
    ).fetchall()
    items = [dict(r) for r in rows]
    q_norm, alias_sets, matched_names = expand_query_with_aliases(conn, q)
    if not q_norm:
        return items, []
    scored: list[tuple[int, dict[str, Any]]] = []
    for item in items:
        s = _score_search_match(
            q_norm=q_norm,
            alias_sets=alias_sets,
            title_norm=normalize_vn(item["collection_label"]),
            tags_norm="",
            filename_norm=normalize_vn(item["rel_path"]),
            collection_norm=normalize_vn(item["collection_label"]),
            full_blob=build_search_blob([item["collection_label"], item["rel_path"], item["content"]]),
        )
        if s > 0:
            item["_score"] = s
            scored.append((s, item))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["rel_path"]))
    return [pair[1] for pair in scored], matched_names


COLLECTION_DEFS: dict[str, dict[str, Any]] = {
    "mayuki": {
        "slug": "mayuki",
        "title": "Mayuki",
        "subtitle": "Những khoảnh khắc, cụm sinh nhật Mayuyu, ghi chú và các bản live dài của Mayuyu & Yukirin.",
        "group": "xào cúp pồ",
        "dir_prefix": "xào cúp pồ/Mayuki",
        "note_dirs": ["xào cúp pồ/Mayuki"],
        "doc_query": "",
    },
    "doublematsui": {
        "slug": "doublematsui",
        "title": "DoubleMatsui",
        "subtitle": "Góc lưu niệm Matsui Jurina & Matsui Rena cùng ghi chú nguồn cảm hứng làm blog.",
        "group": "xào cúp pồ",
        "dir_prefix": "xào cúp pồ/DoubleMatsui",
        "note_dirs": ["xào cúp pồ/DoubleMatsui"],
        "doc_query": "",
    },
    "anni": {
        "slug": "anni",
        "title": "Kỷ niệm",
        "subtitle": "Các dấu mốc kỷ niệm 10 năm, 20 năm, Team K và Team B của AKB48.",
        "group": "Anni",
        "dir_prefix": "",
        "note_dirs": ["Anni"],
        "doc_query": "Anni",
    },
    "akbingo": {
        "slug": "akbingo",
        "title": "AKBINGO!",
        "subtitle": "Các trích đoạn Dokkiri, Muchaburi và bảng ghi chú tập AKBINGO!.",
        "group": "akbingo",
        "dir_prefix": "",
        "note_dirs": ["akbingo"],
        "doc_query": "AKBINGO",
    },
    "xao-cup-po": {
        "slug": "xao-cup-po",
        "title": "Xào cúp pồ",
        "subtitle": "Tổng hợp các nhánh Mayuki, KojiYuu, AtsuMina, DoubleMatsui và SayuMai.",
        "group": "xào cúp pồ",
        "dir_prefix": "",
        "note_dirs": ["xào cúp pồ"],
        "doc_query": "",
    },
    "kojiyuu": {
        "slug": "kojiyuu",
        "title": "KojiYuu",
        "subtitle": "Các khoảnh khắc giữa Kojima Haruna và Oshima Yuko.",
        "group": "xào cúp pồ",
        "dir_prefix": "xào cúp pồ/KojiYuu",
        "note_dirs": ["xào cúp pồ/KojiYuu"],
        "doc_query": "",
    },
    "atsumina": {
        "slug": "atsumina",
        "title": "AtsuMina",
        "subtitle": "Các khoảnh khắc giữa Maeda Atsuko và Takahashi Minami.",
        "group": "xào cúp pồ",
        "dir_prefix": "xào cúp pồ/AtsuMina",
        "note_dirs": ["xào cúp pồ/AtsuMina"],
        "doc_query": "",
    },
    "sayumai": {
        "slug": "sayumai",
        "title": "SayuMai",
        "subtitle": "Khoảnh khắc Shiraishi Mai & Matsumura Sayuri kèm ghi chú ghép tay.",
        "group": "xào cúp pồ",
        "dir_prefix": "xào cúp pồ/SayuMai",
        "note_dirs": ["xào cúp pồ/SayuMai"],
        "doc_query": "",
    },
}

DIR_TO_COLLECTION_SLUG: dict[str, str] = {
    "xào cúp pồ/Mayuki": "mayuki",
    "xào cúp pồ/DoubleMatsui": "doublematsui",
    "xào cúp pồ/KojiYuu": "kojiyuu",
    "xào cúp pồ/AtsuMina": "atsumina",
    "xào cúp pồ/SayuMai": "sayumai",
    "xào cúp pồ": "xao-cup-po",
    "Anni": "anni",
    "akbingo": "akbingo",
}


def get_collection_detail(
    conn: sqlite3.Connection,
    slug: str,
    *,
    branch_dir: str = "",
    q: str = "",
    only_txt: bool = False,
) -> dict[str, Any] | None:
    spec = COLLECTION_DEFS.get(slug)
    if not spec:
        return None

    base_dir = spec["dir_prefix"]
    base_group = spec["group"]
    active_dir = branch_dir.strip() if branch_dir.strip() else base_dir

    # Ensure branch_dir stays within the collection's scope
    if base_dir and active_dir != base_dir and not active_dir.startswith(f"{base_dir}/"):
        active_dir = base_dir

    media_items, matched_aliases = search_media(
        conn,
        q=q,
        group=base_group,
        dir_prefix=active_dir,
        only_with_txt=only_txt,
    )

    # Sub-branches strictly inside this collection
    if base_dir:
        sub_rows = conn.execute(
            """
            SELECT dir_rel, COUNT(*) AS total
            FROM media
            WHERE is_missing = 0 AND (dir_rel = ? OR dir_rel LIKE ?)
            GROUP BY dir_rel
            ORDER BY dir_rel ASC
            """,
            (base_dir, f"{base_dir}/%"),
        ).fetchall()
        subbranches = []
        if len(sub_rows) > 1:
            for r in sub_rows:
                lbl = "Sinh nhật Mayuyu" if r["dir_rel"].endswith("/sinh nhật") else spec["title"]
                subbranches.append({"dir_rel": r["dir_rel"], "label": lbl, "total": r["total"]})
    else:
        subbranches = get_subbranch_stats(conn, base_group)

    # Inline collection notes (`1 - note.txt`) for this collection
    notes: list[dict[str, Any]] = []
    for nd in spec["note_dirs"]:
        found_notes, _ = list_collection_notes(conn, dir_rel=nd)
        notes.extend(found_notes)

    # Long videos (> 1 GB) belonging to this collection
    long_videos, _ = search_documents(
        conn,
        doc_kind="long_video",
        group=base_group,
        dir_prefix=base_dir,
        include_long_videos=True,
    )

    # Related documents (e.g. Excel workbooks for AKBINGO! or Anni)
    related_docs: list[dict[str, Any]] = []
    if spec.get("doc_query"):
        related_docs, _ = search_documents(
            conn, q=spec["doc_query"], include_long_videos=False
        )

    # Related published journal posts (posts that attach any media from this collection's scope)
    all_scope_ids = [
        r["id"]
        for r in conn.execute(
            """
            SELECT id FROM media
            WHERE collection_group = ?
              AND (? = '' OR dir_rel = ? OR dir_rel LIKE ?)
            """,
            (base_group, base_dir, base_dir, f"{base_dir}/%"),
        ).fetchall()
    ]
    related_posts: list[dict[str, Any]] = []
    if all_scope_ids:
        placeholders = ",".join("?" for _ in all_scope_ids)
        post_rows = conn.execute(
            f"""
            SELECT DISTINCT p.*
            FROM posts p
            JOIN post_media pm ON pm.post_id = p.id
            WHERE pm.media_id IN ({placeholders}) AND p.status = 'published'
            ORDER BY p.is_pinned DESC, COALESCE(p.published_at, p.updated_at) DESC
            """,
            all_scope_ids,
        ).fetchall()
        related_posts = [enrich_post(conn, dict(r)) for r in post_rows]

    # Child collection quick links (useful for xào cúp pồ overview)
    child_collections = []
    if slug == "xao-cup-po":
        for child_slug in ("mayuki", "kojiyuu", "atsumina", "doublematsui", "sayumai"):
            c_spec = COLLECTION_DEFS[child_slug]
            cnt = conn.execute(
                "SELECT COUNT(*) FROM media WHERE is_missing = 0 AND (dir_rel = ? OR dir_rel LIKE ?)",
                (c_spec["dir_prefix"], f"{c_spec['dir_prefix']}/%"),
            ).fetchone()[0]
            if cnt > 0:
                child_collections.append({"slug": child_slug, "title": c_spec["title"], "total": cnt})

    return {
        "spec": spec,
        "media_items": media_items,
        "matched_aliases": matched_aliases,
        "subbranches": subbranches,
        "active_dir": active_dir,
        "notes": notes,
        "long_videos": long_videos,
        "related_docs": related_docs,
        "related_posts": related_posts,
        "child_collections": child_collections,
    }


def search_all_vault(conn: sqlite3.Connection, q: str) -> dict[str, Any]:
    """
    Unified read-only search across published posts, drafts (kept clearly separate),
    playable media, documents + long videos, and collection notes.
    """
    query = q.strip()
    if not query:
        return {
            "q": "",
            "matched_aliases": [],
            "posts": [],
            "drafts": [],
            "media": [],
            "documents": [],
            "notes": [],
            "total": 0,
            "docs_first": False,
        }

    pub_posts, a1 = search_posts(conn, q=query, status="published")
    draft_posts, a2 = search_posts(conn, q=query, status="draft")
    media_items, a3 = search_media(conn, q=query)
    doc_items, a4 = search_documents(conn, q=query, include_long_videos=True)
    note_items, a5 = list_collection_notes(conn, q=query)

    aliases: list[str] = []
    for lst in (a1, a2, a3, a4, a5):
        for name in lst:
            if name not in aliases:
                aliases.append(name)

    # Highlight documents section above media when a document has a direct strong title/filename match
    top_doc_score = doc_items[0].get("_score", 0) if doc_items else 0
    top_media_score = media_items[0].get("_score", 0) if media_items else 0
    docs_first = bool(doc_items) and (top_doc_score >= top_media_score or top_doc_score >= 90)

    for n in note_items:
        slug = DIR_TO_COLLECTION_SLUG.get(n["dir_rel"], "")
        n["target_url"] = f"/collections/{slug}" if slug else "/library"

    total = len(pub_posts) + len(media_items) + len(doc_items) + len(note_items)
    return {
        "q": query,
        "matched_aliases": aliases,
        "posts": pub_posts,
        "drafts": draft_posts,
        "media": media_items,
        "documents": doc_items,
        "notes": note_items,
        "total": total,
        "docs_first": docs_first,
    }
