from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.config import AppConfig
from app.db import get_db, utc_now_iso
from app.text_utils import (
    build_search_blob,
    clean_display_title,
    collection_group_for,
    collection_label_for,
    folder_context_label_for,
    normalize_match_stem,
)

VIDEO_EXTS: dict[str, str] = {
    ".mp4": "video/mp4",
}

LONG_VIDEO_EXTS: dict[str, str] = {
    ".mp4": "video/mp4",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}

IMAGE_EXTS: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

DOCUMENT_EXTS: dict[str, tuple[str, str]] = {
    ".pdf": ("pdf", "application/pdf"),
    ".xlsx": ("excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ".xls": ("excel", "application/vnd.ms-excel"),
    ".docx": ("word", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".doc": ("word", "application/msword"),
}

IGNORED_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
IGNORED_DIRS = {"$syncfs", ".shortcut-targets-by-id", ".tmp.drivedownload", ".tmp.driveupload"}
TEMP_EXTS = {".tmp", ".part", ".crdownload", ".download", ".partial", ".opdownload"}

_SCAN_LOCKS_GUARD = threading.Lock()
_SCAN_LOCKS: dict[str, threading.Lock] = {}


def get_scan_lock(db_path: Path) -> threading.Lock:
    key = str(db_path.resolve())
    with _SCAN_LOCKS_GUARD:
        lock = _SCAN_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _SCAN_LOCKS[key] = lock
        return lock


def is_temp_or_system_file(filename: str) -> bool:
    low = filename.lower()
    if low in IGNORED_NAMES or filename.startswith("~$") or filename.startswith("."):
        return True
    if low.startswith(".goutputstream") or ".goutputstream" in low:
        return True
    _, ext = os.path.splitext(low)
    return ext in TEMP_EXTS

# Known real-vault manual TXT pairing mentioned in project brief
KNOWN_MANUAL_TXT_PAIRS: list[tuple[str, str]] = [
    (
        "xào cúp pồ/SayuMai/OPV Sự Thật Là Thật - SayuMai.mp4",
        "xào cúp pồ/SayuMai/New Text Document.txt",
    ),
]


@dataclass
class ScanResult:
    ok: bool
    scan_seq: int = 0
    started_at: str = ""
    finished_at: str = ""
    duration_ms: int = 0
    total_media: int = 0
    video_count: int = 0
    image_count: int = 0
    new_count: int = 0
    updated_count: int = 0
    unchanged_count: int = 0
    missing_count: int = 0
    txt_matched_count: int = 0
    collection_notes_count: int = 0
    oversized_count: int = 0
    outside_v1_count: int = 0
    # Granular per-type discovery counts (GĐ 3B)
    new_videos: int = 0
    new_images: int = 0
    new_docs: int = 0
    new_excel: int = 0
    new_pdf: int = 0
    new_word: int = 0
    new_long_videos: int = 0
    new_notes: int = 0
    updated_docs: int = 0
    missing_docs: int = 0
    skipped_temp_count: int = 0
    unsupported_ext_count: int = 0
    total_new_all: int = 0
    change_summary_vi: str = ""
    error: str = ""
    oversized_files: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def format_new_items_vi(res: ScanResult) -> str:
    """Produce a clear, human-readable Vietnamese breakdown of newly discovered files."""
    parts: list[str] = []
    if res.new_videos:
        parts.append(f"{res.new_videos} video")
    if res.new_images:
        parts.append(f"{res.new_images} ảnh")
    if res.new_docs:
        sub: list[str] = []
        if res.new_excel:
            sub.append(f"{res.new_excel} Excel")
        if res.new_pdf:
            sub.append(f"{res.new_pdf} PDF")
        if res.new_word:
            sub.append(f"{res.new_word} Word")
        detail = f" ({', '.join(sub)})" if sub else ""
        parts.append(f"{res.new_docs} tài liệu{detail}")
    if res.new_long_videos:
        parts.append(f"{res.new_long_videos} video dài")
    if res.new_notes:
        parts.append(f"{res.new_notes} ghi chú kho")

    if not parts:
        return ""
    if len(parts) == 1:
        return f"Có {parts[0]} mới"
    return f"Có {', '.join(parts[:-1])} và {parts[-1]} mới"


def _read_txt_safely(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1258", "cp1252"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
        except OSError:
            return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _to_rel_posix(path: Path, root: Path) -> str:
    rel = path.relative_to(root).as_posix()
    return unicodedata.normalize("NFC", rel)


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _recompute_media_search_text(
    display_title: str,
    filename: str,
    collection_label: str,
    source_caption: str,
    txt_content: str,
    user_note: str,
    tags_text: str,
) -> str:
    return build_search_blob(
        [
            display_title,
            filename,
            collection_label,
            source_caption,
            txt_content,
            user_note,
            tags_text,
        ]
    )


def scan_library(config: AppConfig, *, trigger: str = "manual") -> ScanResult:
    """
    Read-only, idempotent, mutex-protected scan of the configured source directory into SQLite.
    Never writes to source_dir and never reads content of oversized files (> max_file_bytes).
    """
    lock = get_scan_lock(config.db_path)
    with lock:
        return _scan_library_locked(config, trigger=trigger)


def _scan_library_locked(config: AppConfig, *, trigger: str = "manual") -> ScanResult:
    t0 = time.perf_counter()
    started_at = utc_now_iso()
    source_dir = config.source_dir

    if not source_dir.exists() or not source_dir.is_dir():
        err_msg = f"Không thể truy cập thư mục nguồn: {source_dir}"
        res = ScanResult(
            ok=False,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_ms=int((time.perf_counter() - t0) * 1000),
            error=err_msg,
        )
        with get_db(config.db_path) as conn:
            _set_setting(conn, "last_scan_error", err_msg)
            _set_setting(conn, "last_scan_attempt_at", res.finished_at)
        return res

    # Pass 1: Walk filesystem using stat metadata only (never open oversized/media/doc files)
    discovered_media: dict[str, dict] = {}
    discovered_docs: dict[str, dict] = {}
    discovered_txts_by_dir: dict[str, list[dict]] = {}
    discovered_txts_by_rel: dict[str, dict] = {}
    discovered_collection_notes: dict[str, dict] = {}
    discovered_skipped: dict[str, dict] = {}
    skipped_temp_count = 0
    unsupported_ext_count = 0

    try:
        for dirpath, dirnames, filenames in os.walk(source_dir):
            # Ignore hidden/system/Drive staging directories
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and d.lower() not in IGNORED_DIRS
            )
            current_dir = Path(dirpath)
            dir_rel = "" if current_dir == source_dir else _to_rel_posix(current_dir, source_dir)

            for fn in sorted(filenames):
                if is_temp_or_system_file(fn):
                    if fn.lower() not in IGNORED_NAMES:
                        skipped_temp_count += 1
                    continue

                full_path = current_dir / fn
                try:
                    st = full_path.stat()
                except OSError:
                    continue

                size_bytes = int(st.st_size)
                mtime_ns = int(st.st_mtime_ns)
                rel_path = _to_rel_posix(full_path, source_dir)
                stem, ext = os.path.splitext(fn)
                ext_low = ext.lower()

                # Threshold check BEFORE opening any file
                if size_bytes > config.max_file_bytes:
                    discovered_skipped[rel_path] = {
                        "rel_path": rel_path,
                        "filename": fn,
                        "size_bytes": size_bytes,
                        "reason": "oversized",
                    }
                    if ext_low in LONG_VIDEO_EXTS:
                        d_title, _ = clean_display_title(stem)
                        discovered_docs[rel_path] = {
                            "rel_path": rel_path,
                            "dir_rel": dir_rel,
                            "collection_group": collection_group_for(dir_rel),
                            "collection_label": folder_context_label_for(dir_rel),
                            "filename": unicodedata.normalize("NFC", fn),
                            "stem": unicodedata.normalize("NFC", stem),
                            "ext": ext_low,
                            "doc_kind": "long_video",
                            "mime_type": LONG_VIDEO_EXTS[ext_low],
                            "size_bytes": size_bytes,
                            "mtime_ns": mtime_ns,
                            "display_title": d_title,
                        }
                    continue

                if ext_low in VIDEO_EXTS or ext_low in IMAGE_EXTS:
                    media_type = "video" if ext_low in VIDEO_EXTS else "image"
                    mime_type = VIDEO_EXTS.get(ext_low) or IMAGE_EXTS[ext_low]
                    discovered_media[rel_path] = {
                        "rel_path": rel_path,
                        "dir_rel": dir_rel,
                        "collection_group": collection_group_for(dir_rel),
                        "collection_label": collection_label_for(dir_rel),
                        "filename": unicodedata.normalize("NFC", fn),
                        "stem": unicodedata.normalize("NFC", stem),
                        "norm_stem": normalize_match_stem(stem),
                        "ext": ext_low,
                        "media_type": media_type,
                        "mime_type": mime_type,
                        "size_bytes": size_bytes,
                        "mtime_ns": mtime_ns,
                    }
                elif ext_low == ".txt":
                    txt_info = {
                        "rel_path": rel_path,
                        "dir_rel": dir_rel,
                        "filename": unicodedata.normalize("NFC", fn),
                        "stem": unicodedata.normalize("NFC", stem),
                        "norm_stem": normalize_match_stem(stem),
                        "size_bytes": size_bytes,
                        "mtime_ns": mtime_ns,
                        "full_path": full_path,
                    }
                    if normalize_match_stem(stem) == "1 - note":
                        discovered_collection_notes[rel_path] = txt_info
                    else:
                        discovered_txts_by_dir.setdefault(dir_rel, []).append(txt_info)
                        discovered_txts_by_rel[rel_path] = txt_info
                elif ext_low in DOCUMENT_EXTS:
                    doc_kind, doc_mime = DOCUMENT_EXTS[ext_low]
                    d_title = unicodedata.normalize("NFC", stem).strip() or fn
                    discovered_docs[rel_path] = {
                        "rel_path": rel_path,
                        "dir_rel": dir_rel,
                        "collection_group": collection_group_for(dir_rel),
                        "collection_label": folder_context_label_for(dir_rel),
                        "filename": unicodedata.normalize("NFC", fn),
                        "stem": unicodedata.normalize("NFC", stem),
                        "ext": ext_low,
                        "doc_kind": doc_kind,
                        "mime_type": doc_mime,
                        "size_bytes": size_bytes,
                        "mtime_ns": mtime_ns,
                        "display_title": d_title,
                    }
                    discovered_skipped[rel_path] = {
                        "rel_path": rel_path,
                        "filename": fn,
                        "size_bytes": size_bytes,
                        "reason": "outside_v1",
                    }
                else:
                    unsupported_ext_count += 1
                    discovered_skipped[rel_path] = {
                        "rel_path": rel_path,
                        "filename": fn,
                        "size_bytes": size_bytes,
                        "reason": "unsupported_ext",
                    }
    except OSError as exc:
        err_msg = f"Lỗi khi đọc thư mục nguồn: {exc}"
        res = ScanResult(
            ok=False,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_ms=int((time.perf_counter() - t0) * 1000),
            error=err_msg,
        )
        with get_db(config.db_path) as conn:
            _set_setting(conn, "last_scan_error", err_msg)
            _set_setting(conn, "last_scan_attempt_at", res.finished_at)
        return res

    # Build directory -> normalized_stem -> list of TXT candidates
    txt_index: dict[tuple[str, str], list[dict]] = {}
    for dir_rel, txts in discovered_txts_by_dir.items():
        for t in txts:
            txt_index.setdefault((dir_rel, t["norm_stem"]), []).append(t)

    # Also track how many media share the same (dir_rel, norm_stem) to detect ambiguity
    media_stem_counts: dict[tuple[str, str], int] = {}
    for m in discovered_media.values():
        key = (m["dir_rel"], m["norm_stem"])
        media_stem_counts[key] = media_stem_counts.get(key, 0) + 1

    now_iso = utc_now_iso()
    new_count = 0
    new_videos = 0
    new_images = 0
    updated_count = 0
    unchanged_count = 0
    txt_matched_count = 0
    new_docs = 0
    new_excel = 0
    new_pdf = 0
    new_word = 0
    new_long_videos = 0
    updated_docs = 0
    new_notes = 0

    with get_db(config.db_path) as conn:
        prev_seq = int(_get_setting(conn, "scan_seq", "0") or "0")
        scan_seq = prev_seq + 1
        _set_setting(conn, "scan_seq", str(scan_seq))

        # Load existing media rows & manual TXT links
        existing_rows = {
            row["rel_path"]: dict(row)
            for row in conn.execute("SELECT * FROM media").fetchall()
        }
        manual_links_by_media_id = {
            row["media_id"]: row["txt_rel_path"]
            for row in conn.execute("SELECT media_id, txt_rel_path FROM manual_txt_links").fetchall()
        }
        manual_cleared_set = set(
            json.loads(_get_setting(conn, "known_manual_cleared", "[]") or "[]")
        )

        # Upsert discovered media
        for rel_path, m in discovered_media.items():
            existing = existing_rows.get(rel_path)

            # Determine TXT pairing
            paired_txt: dict | None = None
            match_mode = "none"
            candidates_rel: list[str] = []

            if existing and existing["id"] in manual_links_by_media_id:
                manual_rel = manual_links_by_media_id[existing["id"]]
                match_mode = "manual"
                paired_txt = discovered_txts_by_rel.get(manual_rel)
                if paired_txt is None:
                    # Keep manual link path even if TXT temporarily missing
                    paired_txt = {"rel_path": manual_rel, "mtime_ns": None, "full_path": None}
            else:
                key = (m["dir_rel"], m["norm_stem"])
                stem_txts = txt_index.get(key, [])
                if len(stem_txts) == 1 and media_stem_counts.get(key, 0) == 1:
                    paired_txt = stem_txts[0]
                    match_mode = "auto"
                elif len(stem_txts) >= 1:
                    match_mode = "ambiguous"
                    candidates_rel = [t["rel_path"] for t in stem_txts]

            txt_rel_path = paired_txt["rel_path"] if paired_txt else None
            txt_mtime_ns = paired_txt["mtime_ns"] if paired_txt else None

            if existing is None:
                display_title, source_caption = clean_display_title(m["stem"])
                txt_content = ""
                if paired_txt and paired_txt.get("full_path"):
                    txt_content = _read_txt_safely(paired_txt["full_path"])
                    txt_matched_count += 1
                search_text = _recompute_media_search_text(
                    display_title,
                    m["filename"],
                    m["collection_label"],
                    source_caption,
                    txt_content,
                    "",
                    "",
                )
                cur = conn.execute(
                    """
                    INSERT INTO media (
                        rel_path, dir_rel, collection_group, collection_label,
                        filename, stem, ext, media_type, mime_type,
                        size_bytes, mtime_ns, display_title, title_edited, source_caption,
                        paired_txt_rel_path, txt_match_mode, txt_candidates_json,
                        txt_content, txt_mtime_ns,
                        user_note, tags_text, is_favorite, is_missing,
                        first_seen_scan, last_seen_scan, first_seen_at, last_seen_at, search_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, '', '', 0, 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel_path,
                        m["dir_rel"],
                        m["collection_group"],
                        m["collection_label"],
                        m["filename"],
                        m["stem"],
                        m["ext"],
                        m["media_type"],
                        m["mime_type"],
                        m["size_bytes"],
                        m["mtime_ns"],
                        display_title,
                        source_caption,
                        txt_rel_path,
                        match_mode,
                        json.dumps(candidates_rel, ensure_ascii=False),
                        txt_content,
                        txt_mtime_ns,
                        scan_seq,
                        scan_seq,
                        now_iso,
                        now_iso,
                        search_text,
                    ),
                )
                new_media_id = cur.lastrowid
                existing_rows[rel_path] = {
                    "id": new_media_id,
                    "rel_path": rel_path,
                    "display_title": display_title,
                    "title_edited": 0,
                    "source_caption": source_caption,
                    "user_note": "",
                    "tags_text": "",
                    "filename": m["filename"],
                    "collection_label": m["collection_label"],
                }
                new_count += 1
                if m["media_type"] == "video":
                    new_videos += 1
                else:
                    new_images += 1
            else:
                # Check if anything actually changed (metadata, missing flag, or TXT)
                media_changed = (
                    existing["size_bytes"] != m["size_bytes"]
                    or existing["mtime_ns"] != m["mtime_ns"]
                    or existing["is_missing"] != 0
                    or existing["collection_label"] != m["collection_label"]
                )
                txt_changed = (
                    existing["paired_txt_rel_path"] != txt_rel_path
                    or existing["txt_match_mode"] != match_mode
                    or existing["txt_mtime_ns"] != txt_mtime_ns
                    or existing["txt_candidates_json"] != json.dumps(candidates_rel, ensure_ascii=False)
                )

                if paired_txt and paired_txt.get("full_path"):
                    txt_matched_count += 1

                if media_changed or txt_changed:
                    if paired_txt and paired_txt.get("full_path"):
                        if (
                            existing["paired_txt_rel_path"] == txt_rel_path
                            and existing["txt_mtime_ns"] == txt_mtime_ns
                            and existing["txt_content"]
                        ):
                            txt_content = existing["txt_content"]
                        else:
                            txt_content = _read_txt_safely(paired_txt["full_path"])
                    elif match_mode == "manual" and existing["txt_content"]:
                        txt_content = existing["txt_content"]
                    else:
                        txt_content = ""

                    display_title = existing["display_title"]
                    source_caption = existing["source_caption"]
                    if not existing["title_edited"]:
                        display_title, source_caption = clean_display_title(m["stem"])

                    search_text = _recompute_media_search_text(
                        display_title,
                        m["filename"],
                        m["collection_label"],
                        source_caption,
                        txt_content,
                        existing["user_note"],
                        existing["tags_text"],
                    )
                    conn.execute(
                        """
                        UPDATE media SET
                            dir_rel = ?, collection_group = ?, collection_label = ?,
                            filename = ?, stem = ?, ext = ?, media_type = ?, mime_type = ?,
                            size_bytes = ?, mtime_ns = ?, display_title = ?, source_caption = ?,
                            paired_txt_rel_path = ?, txt_match_mode = ?, txt_candidates_json = ?,
                            txt_content = ?, txt_mtime_ns = ?,
                            is_missing = 0, last_seen_scan = ?, last_seen_at = ?, search_text = ?
                        WHERE id = ?
                        """,
                        (
                            m["dir_rel"],
                            m["collection_group"],
                            m["collection_label"],
                            m["filename"],
                            m["stem"],
                            m["ext"],
                            m["media_type"],
                            m["mime_type"],
                            m["size_bytes"],
                            m["mtime_ns"],
                            display_title,
                            source_caption,
                            txt_rel_path,
                            match_mode,
                            json.dumps(candidates_rel, ensure_ascii=False),
                            txt_content,
                            txt_mtime_ns,
                            scan_seq,
                            now_iso,
                            search_text,
                            existing["id"],
                        ),
                    )
                    updated_count += 1
                else:
                    conn.execute(
                        "UPDATE media SET last_seen_scan = ?, last_seen_at = ? WHERE id = ?",
                        (scan_seq, now_iso, existing["id"]),
                    )
                    unchanged_count += 1

        # Auto-register known manual TXT pairs if present & not explicitly cleared
        for media_rel, txt_rel in KNOWN_MANUAL_TXT_PAIRS:
            norm_m_rel = unicodedata.normalize("NFC", media_rel)
            norm_t_rel = unicodedata.normalize("NFC", txt_rel)
            if (
                norm_m_rel in discovered_media
                and norm_t_rel in discovered_txts_by_rel
                and norm_m_rel not in manual_cleared_set
            ):
                row = conn.execute(
                    "SELECT * FROM media WHERE rel_path = ?", (norm_m_rel,)
                ).fetchone()
                if row and row["id"] not in manual_links_by_media_id:
                    tinfo = discovered_txts_by_rel[norm_t_rel]
                    txt_content = _read_txt_safely(tinfo["full_path"])
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO manual_txt_links (media_id, txt_rel_path, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (row["id"], norm_t_rel, now_iso),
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
                        UPDATE media SET
                            paired_txt_rel_path = ?, txt_match_mode = 'manual',
                            txt_content = ?, txt_mtime_ns = ?, search_text = ?
                        WHERE id = ?
                        """,
                        (norm_t_rel, txt_content, tinfo["mtime_ns"], search_text, row["id"]),
                    )
                    txt_matched_count += 1

        # Mark previously seen media not found in this scan as temporarily missing (preserve rows!)
        missing_rows = conn.execute(
            "SELECT id, rel_path FROM media WHERE last_seen_scan < ?",
            (scan_seq,),
        ).fetchall()
        for r in missing_rows:
            conn.execute("UPDATE media SET is_missing = 1 WHERE id = ?", (r["id"],))
        missing_count = conn.execute("SELECT COUNT(*) FROM media WHERE is_missing = 1").fetchone()[0]

        # Upsert collection_notes (`1 - note.txt`)
        existing_note_paths = {
            r["rel_path"]
            for r in conn.execute("SELECT rel_path FROM collection_notes").fetchall()
        }
        conn.execute("UPDATE collection_notes SET is_missing = 1")
        for rel_path, ninfo in discovered_collection_notes.items():
            if rel_path not in existing_note_paths:
                new_notes += 1
            existing_note = conn.execute(
                "SELECT mtime_ns, content FROM collection_notes WHERE rel_path = ?",
                (rel_path,),
            ).fetchone()
            if existing_note and existing_note["mtime_ns"] == ninfo["mtime_ns"]:
                content = existing_note["content"]
            else:
                content = _read_txt_safely(ninfo["full_path"])
            conn.execute(
                """
                INSERT INTO collection_notes (rel_path, dir_rel, collection_label, content, mtime_ns, is_missing, updated_at)
                VALUES (?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    dir_rel = excluded.dir_rel,
                    collection_label = excluded.collection_label,
                    content = excluded.content,
                    mtime_ns = excluded.mtime_ns,
                    is_missing = 0,
                    updated_at = excluded.updated_at
                """,
                (
                    rel_path,
                    ninfo["dir_rel"],
                    collection_label_for(ninfo["dir_rel"]),
                    content,
                    ninfo["mtime_ns"],
                    now_iso,
                ),
            )

        # Upsert indexed documents & long videos (PDF, Excel, Word, long_video)
        existing_docs_map = {
            r["rel_path"]: dict(r)
            for r in conn.execute("SELECT rel_path, size_bytes, mtime_ns, is_missing FROM documents").fetchall()
        }
        for rel_path, d in discovered_docs.items():
            prev_doc = existing_docs_map.get(rel_path)
            if prev_doc is None:
                if d["doc_kind"] == "long_video":
                    new_long_videos += 1
                else:
                    new_docs += 1
                    if d["doc_kind"] == "excel":
                        new_excel += 1
                    elif d["doc_kind"] == "pdf":
                        new_pdf += 1
                    elif d["doc_kind"] == "word":
                        new_word += 1
            elif (
                prev_doc["size_bytes"] != d["size_bytes"]
                or prev_doc["mtime_ns"] != d["mtime_ns"]
                or prev_doc["is_missing"] != 0
            ):
                updated_docs += 1
            kind_tokens = {
                "pdf": "pdf tab nhac tai lieu",
                "excel": "excel xlsx bang tinh tai lieu",
                "word": "word docx tai lieu",
                "long_video": "video dai trinh phat ngoai",
            }.get(d["doc_kind"], "")
            doc_search = build_search_blob(
                [
                    d["display_title"],
                    d["filename"],
                    d["rel_path"],
                    d["collection_label"],
                    kind_tokens,
                ]
            )
            conn.execute(
                """
                INSERT INTO documents (
                    rel_path, dir_rel, collection_group, collection_label,
                    filename, stem, ext, doc_kind, mime_type,
                    size_bytes, mtime_ns, display_title,
                    is_missing, last_seen_scan, last_seen_at, search_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    dir_rel = excluded.dir_rel,
                    collection_group = excluded.collection_group,
                    collection_label = excluded.collection_label,
                    filename = excluded.filename,
                    stem = excluded.stem,
                    ext = excluded.ext,
                    doc_kind = excluded.doc_kind,
                    mime_type = excluded.mime_type,
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    display_title = excluded.display_title,
                    is_missing = 0,
                    last_seen_scan = excluded.last_seen_scan,
                    last_seen_at = excluded.last_seen_at,
                    search_text = excluded.search_text
                """,
                (
                    rel_path,
                    d["dir_rel"],
                    d["collection_group"],
                    d["collection_label"],
                    d["filename"],
                    d["stem"],
                    d["ext"],
                    d["doc_kind"],
                    d["mime_type"],
                    d["size_bytes"],
                    d["mtime_ns"],
                    d["display_title"],
                    scan_seq,
                    now_iso,
                    doc_search,
                ),
            )
        conn.execute(
            "UPDATE documents SET is_missing = 1 WHERE last_seen_scan < ?",
            (scan_seq,),
        )
        missing_docs = conn.execute("SELECT COUNT(*) FROM documents WHERE is_missing = 1").fetchone()[0]

        # Refresh skipped_files table
        conn.execute("DELETE FROM skipped_files")
        oversized_list: list[dict] = []
        outside_v1_count = 0
        for s in discovered_skipped.values():
            conn.execute(
                """
                INSERT INTO skipped_files (rel_path, filename, size_bytes, reason, last_seen_scan, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (s["rel_path"], s["filename"], s["size_bytes"], s["reason"], scan_seq, now_iso),
            )
            if s["reason"] == "oversized":
                oversized_list.append(s)
            else:
                outside_v1_count += 1
        oversized_list.sort(key=lambda x: x["size_bytes"], reverse=True)

        # Stats
        video_count = conn.execute(
            "SELECT COUNT(*) FROM media WHERE media_type = 'video' AND is_missing = 0"
        ).fetchone()[0]
        image_count = conn.execute(
            "SELECT COUNT(*) FROM media WHERE media_type = 'image' AND is_missing = 0"
        ).fetchone()[0]
        total_media = video_count + image_count
        coll_notes_count = conn.execute(
            "SELECT COUNT(*) FROM collection_notes WHERE is_missing = 0"
        ).fetchone()[0]

        finished_at = utc_now_iso()
        duration_ms = int((time.perf_counter() - t0) * 1000)
        total_new_all = new_videos + new_images + new_docs + new_long_videos + new_notes

        res = ScanResult(
            ok=True,
            scan_seq=scan_seq,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            total_media=total_media,
            video_count=video_count,
            image_count=image_count,
            new_count=new_count,
            updated_count=updated_count,
            unchanged_count=unchanged_count,
            missing_count=missing_count,
            txt_matched_count=txt_matched_count,
            collection_notes_count=coll_notes_count,
            oversized_count=len(oversized_list),
            outside_v1_count=outside_v1_count,
            new_videos=new_videos,
            new_images=new_images,
            new_docs=new_docs,
            new_excel=new_excel,
            new_pdf=new_pdf,
            new_word=new_word,
            new_long_videos=new_long_videos,
            new_notes=new_notes,
            updated_docs=updated_docs,
            missing_docs=missing_docs,
            skipped_temp_count=skipped_temp_count,
            unsupported_ext_count=unsupported_ext_count,
            total_new_all=total_new_all,
            error="",
            oversized_files=oversized_list,
        )
        res.change_summary_vi = format_new_items_vi(res)
        _set_setting(conn, "last_scan_summary", json.dumps(res.to_dict(), ensure_ascii=False))
        _set_setting(conn, "last_scan_error", "")
        _set_setting(conn, "last_scan_attempt_at", finished_at)

        # Record a non-intrusive change event when new files appear after initial seeding
        if total_new_all > 0 and scan_seq > 1:
            prev_ev_id = int(_get_setting(conn, "last_change_event_id", "0") or "0")
            new_ev_id = prev_ev_id + 1
            links: list[dict[str, str]] = []
            if new_videos or new_images:
                links.append({"label": "Xem Khoảnh khắc mới", "url": "/library?only_new=1"})
            if new_excel:
                links.append({"label": "Mở mục Excel", "url": "/excel"})
            if new_pdf or new_word or new_long_videos:
                links.append({"label": "Mở Tài liệu", "url": "/documents"})
            if new_notes:
                links.append({"label": "Xem Ghi chú kho", "url": "/notes"})
            ev_payload = {
                "event_id": new_ev_id,
                "scan_seq": scan_seq,
                "trigger": trigger,
                "detected_at": finished_at,
                "summary": res.change_summary_vi,
                "total_new_all": total_new_all,
                "new_videos": new_videos,
                "new_images": new_images,
                "new_docs": new_docs,
                "new_excel": new_excel,
                "new_pdf": new_pdf,
                "new_word": new_word,
                "new_long_videos": new_long_videos,
                "new_notes": new_notes,
                "links": links,
            }
            _set_setting(conn, "last_change_event_id", str(new_ev_id))
            _set_setting(conn, "last_change_event", json.dumps(ev_payload, ensure_ascii=False))

        return res


def list_all_txt_files_in_source(source_dir: Path, max_file_bytes: int) -> list[str]:
    """Return sorted relative POSIX paths of all non-note TXT files currently in source_dir."""
    if not source_dir.exists() or not source_dir.is_dir():
        return []
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(source_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        current_dir = Path(dirpath)
        for fn in sorted(filenames):
            if fn.lower().endswith(".txt") and not fn.startswith("."):
                full = current_dir / fn
                try:
                    if full.stat().st_size <= max_file_bytes:
                        out.append(_to_rel_posix(full, source_dir))
                except OSError:
                    continue
    return out
