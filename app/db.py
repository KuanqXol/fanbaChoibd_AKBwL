from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.text_utils import DEFAULT_ALIASES, normalize_vn

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT NOT NULL UNIQUE,
    dir_rel TEXT NOT NULL DEFAULT '',
    collection_group TEXT NOT NULL DEFAULT 'root',
    collection_label TEXT NOT NULL DEFAULT 'Góc tổng hợp',
    filename TEXT NOT NULL,
    stem TEXT NOT NULL,
    ext TEXT NOT NULL,
    media_type TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    display_title TEXT NOT NULL,
    title_edited INTEGER NOT NULL DEFAULT 0,
    source_caption TEXT NOT NULL DEFAULT '',
    paired_txt_rel_path TEXT,
    txt_match_mode TEXT NOT NULL DEFAULT 'none',
    txt_candidates_json TEXT NOT NULL DEFAULT '[]',
    txt_content TEXT NOT NULL DEFAULT '',
    txt_mtime_ns INTEGER,
    user_note TEXT NOT NULL DEFAULT '',
    tags_text TEXT NOT NULL DEFAULT '',
    is_favorite INTEGER NOT NULL DEFAULT 0,
    is_missing INTEGER NOT NULL DEFAULT 0,
    poster_source TEXT NOT NULL DEFAULT '',
    poster_version INTEGER NOT NULL DEFAULT 0,
    poster_focus TEXT NOT NULL DEFAULT '50% 25%',
    poster_status TEXT NOT NULL DEFAULT '',
    poster_error TEXT NOT NULL DEFAULT '',
    poster_tried_at TEXT NOT NULL DEFAULT '',
    first_seen_scan INTEGER NOT NULL DEFAULT 1,
    last_seen_scan INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    search_text TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_media_dir_rel ON media(dir_rel);
CREATE INDEX IF NOT EXISTS idx_media_group ON media(collection_group);
CREATE INDEX IF NOT EXISTS idx_media_favorite ON media(is_favorite);
CREATE INDEX IF NOT EXISTS idx_media_missing ON media(is_missing);

CREATE TABLE IF NOT EXISTS manual_txt_links (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    txt_rel_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collection_notes (
    rel_path TEXT PRIMARY KEY,
    dir_rel TEXT NOT NULL,
    collection_label TEXT NOT NULL,
    content TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    is_missing INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skipped_files (
    rel_path TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    last_seen_scan INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT NOT NULL UNIQUE,
    dir_rel TEXT NOT NULL DEFAULT '',
    collection_group TEXT NOT NULL DEFAULT 'root',
    collection_label TEXT NOT NULL DEFAULT 'Thư mục gốc',
    filename TEXT NOT NULL,
    stem TEXT NOT NULL,
    ext TEXT NOT NULL,
    doc_kind TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    display_title TEXT NOT NULL,
    is_missing INTEGER NOT NULL DEFAULT 0,
    preview_meta_json TEXT NOT NULL DEFAULT '{}',
    preview_mtime_ns INTEGER NOT NULL DEFAULT 0,
    preview_size_bytes INTEGER NOT NULL DEFAULT 0,
    preview_version INTEGER NOT NULL DEFAULT 0,
    last_seen_scan INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL,
    search_text TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_documents_kind ON documents(doc_kind);
CREATE INDEX IF NOT EXISTS idx_documents_dir ON documents(dir_rel);
CREATE INDEX IF NOT EXISTS idx_documents_missing ON documents(is_missing);

CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    seed_key TEXT UNIQUE,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    saved_notes TEXT NOT NULL DEFAULT '',
    saved_notes_label TEXT NOT NULL DEFAULT 'Ghi chú lưu từ tệp',
    source_credit TEXT NOT NULL DEFAULT '',
    source_files_json TEXT NOT NULL DEFAULT '[]',
    collection_label TEXT NOT NULL DEFAULT '',
    tags_text TEXT NOT NULL DEFAULT '',
    cover_media_id INTEGER REFERENCES media(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    is_pinned INTEGER NOT NULL DEFAULT 0,
    is_favorite INTEGER NOT NULL DEFAULT 0,
    event_date TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    user_edited INTEGER NOT NULL DEFAULT 0,
    search_text TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_posts_status ON posts(status);
CREATE INDEX IF NOT EXISTS idx_posts_pinned ON posts(is_pinned);
CREATE INDEX IF NOT EXISTS idx_posts_favorite ON posts(is_favorite);

CREATE TABLE IF NOT EXISTS post_media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    caption TEXT NOT NULL DEFAULT '',
    source_txt_rel_path TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_post_media_post ON post_media(post_id, sort_order);
CREATE INDEX IF NOT EXISTS idx_post_media_media ON post_media(media_id);

CREATE TABLE IF NOT EXISTS aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_name TEXT NOT NULL,
    alias TEXT NOT NULL,
    canonical_norm TEXT NOT NULL,
    alias_norm TEXT NOT NULL,
    source_note TEXT NOT NULL DEFAULT '',
    UNIQUE(canonical_name, alias)
);

CREATE INDEX IF NOT EXISTS idx_aliases_norm ON aliases(alias_norm);
CREATE INDEX IF NOT EXISTS idx_aliases_canonical_norm ON aliases(canonical_norm);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def open_connection(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def get_db(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = open_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_media_poster_columns(conn: sqlite3.Connection, posters_dir: Path | None = None) -> None:
    """Backward-compatible migration adding poster tracking columns without altering existing data."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(media)").fetchall()}
    if "poster_source" not in cols:
        conn.execute("ALTER TABLE media ADD COLUMN poster_source TEXT NOT NULL DEFAULT ''")
    if "poster_version" not in cols:
        conn.execute("ALTER TABLE media ADD COLUMN poster_version INTEGER NOT NULL DEFAULT 0")
    if "poster_focus" not in cols:
        conn.execute("ALTER TABLE media ADD COLUMN poster_focus TEXT NOT NULL DEFAULT '50% 25%'")
    if "poster_status" not in cols:
        conn.execute("ALTER TABLE media ADD COLUMN poster_status TEXT NOT NULL DEFAULT ''")
    if "poster_error" not in cols:
        conn.execute("ALTER TABLE media ADD COLUMN poster_error TEXT NOT NULL DEFAULT ''")
    if "poster_tried_at" not in cols:
        conn.execute("ALTER TABLE media ADD COLUMN poster_tried_at TEXT NOT NULL DEFAULT ''")

    # Reconcile poster_status truthfully with actual readable files on disk (never fake 'ready')
    if posters_dir and posters_dir.exists():
        rows = conn.execute(
            "SELECT id, media_type, poster_source, poster_version, poster_status FROM media"
        ).fetchall()
        for r in rows:
            p = posters_dir / f"{r['id']}.jpg"
            has_file = p.is_file() and p.stat().st_size > 0
            if has_file:
                src = r["poster_source"] or ("image" if r["media_type"] == "image" else "legacy")
                ver = int(r["poster_version"] or 0) or max(1, int(p.stat().st_mtime))
                if r["poster_source"] != src or int(r["poster_version"] or 0) != ver or r["poster_status"] != "ready":
                    conn.execute(
                        "UPDATE media SET poster_source = ?, poster_version = ?, poster_status = 'ready', poster_error = '' WHERE id = ?",
                        (src, ver, r["id"]),
                    )
            elif r["poster_status"] == "ready":
                # Cache file was removed externally; clear stale ready status
                conn.execute(
                    "UPDATE media SET poster_status = '', poster_source = '' WHERE id = ?",
                    (r["id"],),
                )


def _migrate_document_preview_columns(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
    if not cols:
        return
    if "preview_meta_json" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN preview_meta_json TEXT NOT NULL DEFAULT '{}'")
    if "preview_mtime_ns" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN preview_mtime_ns INTEGER NOT NULL DEFAULT 0")
    if "preview_size_bytes" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN preview_size_bytes INTEGER NOT NULL DEFAULT 0")
    if "preview_version" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN preview_version INTEGER NOT NULL DEFAULT 0")
    if "preview_source" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN preview_source TEXT NOT NULL DEFAULT 'auto'")
    if "preview_focus" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN preview_focus TEXT NOT NULL DEFAULT '50% 0%'")


def init_db(db_path: Path, posters_dir: Path | None = None) -> None:
    with get_db(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_media_poster_columns(conn, posters_dir=posters_dir)
        _migrate_document_preview_columns(conn)
        seed_default_aliases(conn)


def seed_default_aliases(conn: sqlite3.Connection) -> None:
    for canonical, alias_list, source_note in DEFAULT_ALIASES:
        canonical_norm = normalize_vn(canonical)
        for alias in alias_list:
            alias_norm = normalize_vn(alias)
            if not alias_norm:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO aliases (canonical_name, alias, canonical_norm, alias_norm, source_note)
                VALUES (?, ?, ?, ?, ?)
                """,
                (canonical, alias, canonical_norm, alias_norm, source_note),
            )


def create_sqlite_backup(db_path: Path, backup_dir: Path, label: str = "backup") -> Path:
    """Create a consistent hot backup using the SQLite Online Backup API."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_path = backup_dir / f"luy_akb_{label}_{stamp}.db"
    src = open_connection(db_path)
    dst = sqlite3.connect(str(dest_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest_path
