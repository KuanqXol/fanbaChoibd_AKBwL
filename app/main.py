from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps, ImageStat

from app.config import AppConfig, load_config
from app.db import create_sqlite_backup, get_db, init_db
from app.excel_preview import (
    ensure_excel_preview,
    reset_excel_cover_to_auto,
    save_custom_excel_cover,
    update_excel_cover_focus,
)
from app.scanner import list_all_txt_files_in_source, scan_library
from app.seed import seed_initial_posts
from app.watcher import VaultWatcher
from app.services import (
    COLLECTION_DEFS,
    DIR_TO_COLLECTION_SLUG,
    get_alias_groups,
    get_collection_detail,
    get_collection_stats,
    get_document_by_id,
    get_document_counts,
    get_featured_collections,
    get_last_scan_info,
    get_media_by_id,
    get_post_by_id,
    get_poster_candidates,
    get_poster_progress,
    get_subbranch_stats,
    list_collection_notes,
    record_poster_failure,
    relink_missing_media,
    save_post,
    search_all_vault,
    search_documents,
    search_media,
    search_posts,
    set_manual_txt_link,
    update_media_metadata,
    update_media_poster_meta,
    validate_poster_focus,
)
from app.text_utils import format_size, parse_saved_blocks, split_tags

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"


def _format_date_vn(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    s = str(iso_str).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        yyyy, mm, dd = s[:4], s[5:7], s[8:10]
        return f"{dd}/{mm}/{yyyy}"
    return s


def _safe_return_url(raw: str | None, fallback: str = "/library") -> str:
    if not raw:
        return fallback
    val = raw.strip()
    if val.startswith("/") and not val.startswith("//"):
        return val
    return fallback


def _build_query_url(base: str, params: dict[str, Any], **overrides: Any) -> str:
    merged = dict(params)
    merged.update(overrides)
    clean: list[tuple[str, str]] = []
    for k, v in merged.items():
        if v is None or v == "" or v is False or v == 0:
            continue
        if v is True:
            clean.append((k, "1"))
        else:
            clean.append((k, str(v)))
    if not clean:
        return base
    return f"{base}?{urlencode(clean)}"


def _poster_path(config: AppConfig, media_id: int) -> Path:
    return config.posters_dir / f"{media_id}.jpg"


def _resolve_media_file(config: AppConfig, rel_path: str) -> Path:
    source_root = config.source_dir.resolve()
    candidate = (source_root / rel_path).resolve()
    if not candidate.is_relative_to(source_root):
        raise HTTPException(status_code=403, detail="Đường dẫn nằm ngoài thư mục nguồn.")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Tệp nguồn tạm thời không tồn tại trên đĩa.")
    return candidate


def _ensure_image_poster(config: AppConfig, media_row: dict[str, Any]) -> Path | None:
    poster = _poster_path(config, int(media_row["id"]))
    if poster.is_file():
        return poster
    if media_row.get("media_type") != "image" or media_row.get("is_missing"):
        return None
    try:
        src = _resolve_media_file(config, media_row["rel_path"])
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            elif im.mode == "L":
                im = im.convert("RGB")
            is_portrait = im.height > im.width
            im.thumbnail((960, 960), Image.Resampling.LANCZOS)
            poster.parent.mkdir(parents=True, exist_ok=True)
            im.save(poster, format="JPEG", quality=86, optimize=True)
        focus = "50% 20%" if is_portrait else "50% 35%"
        with get_db(config.db_path) as conn:
            update_media_poster_meta(conn, int(media_row["id"]), source="image", focus=focus)
        return poster
    except Exception:
        return None


def create_app(
    config: AppConfig | None = None,
    auto_init_scan: bool = True,
    enable_watcher: bool | None = None,
) -> FastAPI:
    cfg = config or load_config()
    cfg.ensure_data_dirs()
    init_db(cfg.db_path, posters_dir=cfg.posters_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        cfg.ensure_data_dirs()
        init_db(cfg.db_path, posters_dir=cfg.posters_dir)
        watcher: VaultWatcher | None = None
        if auto_init_scan and cfg.source_dir.exists():
            # Always scan on startup even when DB already has records so offline additions appear right away
            scan_library(cfg, trigger="startup")
            with get_db(cfg.db_path) as conn:
                post_cnt = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
                if post_cnt == 0:
                    seed_initial_posts(conn)
        should_watch = (
            enable_watcher
            if enable_watcher is not None
            else bool(auto_init_scan and cfg.watch_interval_seconds > 0)
        )
        if should_watch and cfg.watch_interval_seconds > 0:
            watcher = VaultWatcher(cfg)
            _app.state.watcher = watcher
            watcher.start()
        else:
            _app.state.watcher = None
        try:
            yield
        finally:
            if watcher is not None:
                watcher.stop()
                _app.state.watcher = None

    app = FastAPI(title="Lụy AKB — Nhật ký cá nhân", lifespan=lifespan)
    app.state.config = cfg
    app.state.watcher = None
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["fmt_size"] = format_size
    templates.env.filters["fmt_date"] = _format_date_vn
    templates.env.filters["parse_blocks"] = parse_saved_blocks
    templates.env.filters["split_tags"] = split_tags

    def has_poster_fn(media_row: dict[str, Any] | None) -> bool:
        if not media_row:
            return False
        if media_row.get("media_type") == "image" and not media_row.get("is_missing"):
            return True
        return _poster_path(cfg, int(media_row["id"])).is_file()

    def poster_url_fn(media_row: dict[str, Any] | None) -> str:
        if not media_row:
            return ""
        mid = int(media_row["id"])
        ver = int(media_row.get("poster_version") or 0)
        if ver <= 0:
            p = _poster_path(cfg, mid)
            if p.is_file():
                ver = int(p.stat().st_mtime)
        return f"/media/{mid}/poster?v={ver}" if ver > 0 else f"/media/{mid}/poster"

    def poster_focus_fn(media_row: dict[str, Any] | None) -> str:
        if not media_row:
            return "50% 25%"
        return media_row.get("poster_focus") or "50% 25%"

    templates.env.globals["has_poster"] = has_poster_fn
    templates.env.globals["poster_url"] = poster_url_fn
    templates.env.globals["poster_focus"] = poster_focus_fn

    def _base_context(request: Request, active_nav: str, **extra: Any) -> dict[str, Any]:
        with get_db(cfg.db_path) as conn:
            last_scan, last_error = get_last_scan_info(conn)
            counts = {
                "published": conn.execute("SELECT COUNT(*) FROM posts WHERE status = 'published'").fetchone()[0],
                "drafts": conn.execute("SELECT COUNT(*) FROM posts WHERE status = 'draft'").fetchone()[0],
                "media": conn.execute("SELECT COUNT(*) FROM media WHERE is_missing = 0").fetchone()[0],
                "missing": conn.execute("SELECT COUNT(*) FROM media WHERE is_missing = 1").fetchone()[0],
                "saved_posts": conn.execute("SELECT COUNT(*) FROM posts WHERE is_favorite = 1").fetchone()[0],
                "saved_media": conn.execute("SELECT COUNT(*) FROM media WHERE is_favorite = 1").fetchone()[0],
                "docs": conn.execute("SELECT COUNT(*) FROM documents WHERE is_missing = 0 AND doc_kind != 'long_video'").fetchone()[0],
                "excel": conn.execute("SELECT COUNT(*) FROM documents WHERE is_missing = 0 AND doc_kind = 'excel'").fetchone()[0],
                "other_docs": conn.execute("SELECT COUNT(*) FROM documents WHERE is_missing = 0 AND doc_kind IN ('pdf', 'word')").fetchone()[0],
                "long_videos": conn.execute("SELECT COUNT(*) FROM documents WHERE is_missing = 0 AND doc_kind = 'long_video'").fetchone()[0],
                "notes": conn.execute("SELECT COUNT(*) FROM collection_notes WHERE is_missing = 0").fetchone()[0],
            }
            ev_id_row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'last_change_event_id'"
            ).fetchone()
            ev_json_row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'last_change_event'"
            ).fetchone()
            current_change_event_id = int(ev_id_row["value"]) if ev_id_row and str(ev_id_row["value"]).isdigit() else 0
            latest_change_event = None
            if ev_json_row and ev_json_row["value"]:
                try:
                    latest_change_event = json.loads(ev_json_row["value"])
                except Exception:
                    latest_change_event = None
        ctx = {
            "request": request,
            "active_nav": active_nav,
            "config": cfg,
            "last_scan": last_scan,
            "last_scan_error": last_error,
            "nav_counts": counts,
            "watch_interval_seconds": cfg.watch_interval_seconds,
            "current_change_event_id": current_change_event_id,
            "latest_change_event": latest_change_event,
            "flash": request.query_params.get("msg", ""),
            "flash_kind": request.query_params.get("kind", "info"),
        }
        ctx.update(extra)
        return ctx

    # ------------------------------------------------------------------
    # 1. NHẬT KÝ (HOME)
    # ------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def home_page(
        request: Request,
        q: str = Query(default=""),
        status: str = Query(default="published"),
        collection: str = Query(default=""),
        tag: str = Query(default=""),
    ):
        view_status = "draft" if status == "draft" else "published"
        with get_db(cfg.db_path) as conn:
            posts, matched_aliases = search_posts(
                conn,
                q=q,
                status=view_status,
                collection=collection,
                tag=tag,
            )
            related_media: list[dict[str, Any]] = []
            if q.strip():
                related_media, m_aliases = search_media(conn, q=q)
                for a in m_aliases:
                    if a not in matched_aliases:
                        matched_aliases.append(a)
                related_media = related_media[:6]

            col_rows = conn.execute(
                """
                SELECT collection_label, COUNT(*) AS cnt
                FROM posts
                WHERE status = 'published' AND collection_label != ''
                GROUP BY collection_label
                ORDER BY cnt DESC, collection_label ASC
                """
            ).fetchall()
            post_collections = [dict(r) for r in col_rows]
            recent_media = conn.execute(
                "SELECT * FROM media WHERE is_missing = 0 ORDER BY mtime_ns DESC LIMIT 6"
            ).fetchall()
            recent_media_list = [dict(r) for r in recent_media]

        pinned_post = None
        feed_posts = posts
        is_default_editorial = (
            view_status == "published" and not q.strip() and not collection and not tag
        )
        if is_default_editorial:
            for idx, p in enumerate(posts):
                if p["is_pinned"]:
                    pinned_post = p
                    feed_posts = posts[:idx] + posts[idx + 1 :]
                    break

        featured_collections: list[dict[str, Any]] = []
        if is_default_editorial:
            pinned_cover_id = (
                pinned_post["cover_media"]["id"]
                if pinned_post and pinned_post.get("cover_media")
                else None
            )
            with get_db(cfg.db_path) as conn:
                featured_collections = get_featured_collections(
                    conn, cfg.posters_dir, exclude_cover_media_id=pinned_cover_id
                )

        return templates.TemplateResponse(
            request,
            "home.html",
            _base_context(
                request,
                "home",
                pinned_post=pinned_post,
                posts=feed_posts,
                featured_collections=featured_collections,
                is_default_editorial=is_default_editorial,
                view_status=view_status,
                q=q,
                collection=collection,
                tag=tag,
                matched_aliases=matched_aliases,
                related_media=related_media,
                post_collections=post_collections,
                recent_media=recent_media_list,
            ),
        )

    # ------------------------------------------------------------------
    # 2. THƯ VIỆN (LIBRARY)
    # ------------------------------------------------------------------
    @app.get("/library", response_class=HTMLResponse)
    def library_page(
        request: Request,
        q: str = Query(default=""),
        group: str = Query(default=""),
        dir_prefix: str = Query(default="", alias="dir"),
        media_type: str = Query(default=""),
        only_new: int = Query(default=0),
        only_txt: int = Query(default=0),
        only_missing: int = Query(default=0),
    ):
        # Infer top-level group from dir_prefix if dir is provided without group
        effective_group = group
        if dir_prefix and not effective_group:
            effective_group = dir_prefix.replace("\\", "/").strip("/").split("/")[0]

        with get_db(cfg.db_path) as conn:
            items, matched_aliases = search_media(
                conn,
                q=q,
                group=effective_group,
                dir_prefix=dir_prefix,
                media_type=media_type,
                only_new=bool(only_new),
                only_with_txt=bool(only_txt),
                only_missing=bool(only_missing),
            )
            groups = get_collection_stats(conn)
            subbranches = get_subbranch_stats(conn, effective_group)
            oversized = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM documents WHERE doc_kind = 'long_video' ORDER BY is_missing ASC, size_bytes DESC"
                ).fetchall()
            ]
            scan_seq = int(
                (conn.execute("SELECT value FROM app_settings WHERE key = 'scan_seq'").fetchone() or {"value": "1"})["value"]
            )
            poster_progress = get_poster_progress(conn, cfg.posters_dir)
            missing_poster_count = poster_progress["missing_videos"]
            context_dir = dir_prefix.strip() or (effective_group if effective_group and effective_group != "root" else "")
            context_notes: list[dict[str, Any]] = []
            if context_dir:
                context_notes, _ = list_collection_notes(conn, dir_rel=context_dir)
            context_collection_slug = DIR_TO_COLLECTION_SLUG.get(context_dir, "")
            extra_doc_hits = 0
            extra_note_hits = 0
            if q.strip():
                d_hits, _ = search_documents(conn, q=q, include_long_videos=True)
                n_hits, _ = list_collection_notes(conn, q=q)
                extra_doc_hits = len(d_hits)
                extra_note_hits = len(n_hits)

        base_params = {
            "q": q.strip(),
            "group": effective_group,
            "dir": dir_prefix.strip(),
            "media_type": media_type,
            "only_new": 1 if only_new else 0,
            "only_txt": 1 if only_txt else 0,
            "only_missing": 1 if only_missing else 0,
        }
        current_library_url = _build_query_url("/library", base_params)

        def lib_url(**overrides: Any) -> str:
            return _build_query_url("/library", base_params, **overrides)

        group_label_map = {g["key"]: g["label"] for g in groups}
        branch_label_map = {b["dir_rel"]: b["label"] for b in subbranches}

        active_filters: list[dict[str, str]] = []
        if base_params["q"]:
            active_filters.append({"label": f"Từ khóa: “{base_params['q']}”", "remove_url": lib_url(q="")})
        if base_params["group"]:
            active_filters.append(
                {
                    "label": f"Nhóm: {group_label_map.get(base_params['group'], base_params['group'])}",
                    "remove_url": lib_url(group="", dir=""),
                }
            )
        if base_params["dir"]:
            active_filters.append(
                {
                    "label": f"Nhánh: {branch_label_map.get(base_params['dir'], base_params['dir'])}",
                    "remove_url": lib_url(dir=""),
                }
            )
        if base_params["media_type"] == "video":
            active_filters.append({"label": "Loại: Video", "remove_url": lib_url(media_type="")})
        elif base_params["media_type"] == "image":
            active_filters.append({"label": "Loại: Ảnh", "remove_url": lib_url(media_type="")})
        if base_params["only_new"]:
            active_filters.append({"label": "Mục mới quét", "remove_url": lib_url(only_new=0)})
        if base_params["only_txt"]:
            active_filters.append({"label": "Có ghi chú TXT", "remove_url": lib_url(only_txt=0)})
        if base_params["only_missing"]:
            active_filters.append({"label": "Tệp tạm thiếu", "remove_url": lib_url(only_missing=0)})

        return templates.TemplateResponse(
            request,
            "library.html",
            _base_context(
                request,
                "library",
                items=items,
                groups=groups,
                subbranches=subbranches,
                oversized=oversized,
                q=q,
                group=effective_group,
                dir_prefix=dir_prefix,
                media_type=media_type,
                only_new=bool(only_new),
                only_txt=bool(only_txt),
                only_missing=bool(only_missing),
                matched_aliases=matched_aliases,
                scan_seq=scan_seq,
                missing_poster_count=missing_poster_count,
                poster_progress=poster_progress,
                lib_url=lib_url,
                active_filters=active_filters,
                current_library_url=current_library_url,
                context_notes=context_notes,
                context_collection_slug=context_collection_slug,
                extra_doc_hits=extra_doc_hits,
                extra_note_hits=extra_note_hits,
            ),
        )

    # ------------------------------------------------------------------
    # 2D. TÌM KIẾM CHUNG TOÀN KHO (UNIFIED SEARCH)
    # ------------------------------------------------------------------
    @app.get("/search", response_class=HTMLResponse)
    def search_page(
        request: Request,
        q: str = Query(default=""),
        scope: str = Query(default="all"),
    ):
        clean_scope = scope if scope in ("all", "posts", "media", "documents", "notes") else "all"
        with get_db(cfg.db_path) as conn:
            results = search_all_vault(conn, q)

        base_params = {"q": q.strip(), "scope": "" if clean_scope == "all" else clean_scope}
        current_search_url = _build_query_url("/search", base_params)

        def search_url(**overrides: Any) -> str:
            return _build_query_url("/search", base_params, **overrides)

        return templates.TemplateResponse(
            request,
            "search.html",
            _base_context(
                request,
                "search",
                res=results,
                q=q.strip(),
                scope=clean_scope,
                search_url=search_url,
                current_search_url=current_search_url,
            ),
        )

    # ------------------------------------------------------------------
    # 2C. TRANG BỘ SƯU TẬP (MAYUKI, DOUBLEMATSUI, KỶ NIỆM, AKBINGO!...)
    # ------------------------------------------------------------------
    @app.get("/collections/{slug}", response_class=HTMLResponse)
    def collection_page(
        request: Request,
        slug: str,
        branch: str = Query(default=""),
        q: str = Query(default=""),
        only_txt: int = Query(default=0),
    ):
        with get_db(cfg.db_path) as conn:
            data = get_collection_detail(
                conn,
                slug,
                branch_dir=branch,
                q=q,
                only_txt=bool(only_txt),
            )
        if not data:
            raise HTTPException(status_code=404, detail="Không tìm thấy bộ sưu tập.")

        base_params = {
            "branch": branch.strip(),
            "q": q.strip(),
            "only_txt": 1 if only_txt else 0,
        }
        current_col_url = _build_query_url(f"/collections/{slug}", base_params)

        def col_url(**overrides: Any) -> str:
            return _build_query_url(f"/collections/{slug}", base_params, **overrides)

        return templates.TemplateResponse(
            request,
            "collection.html",
            _base_context(
                request,
                "library",
                col=data,
                slug=slug,
                branch=branch.strip(),
                q=q,
                only_txt=bool(only_txt),
                col_url=col_url,
                current_col_url=current_col_url,
            ),
        )

    # ------------------------------------------------------------------
    # 2A-EXCEL. MỤC EXCEL RIÊNG VỚI ẢNH XEM TRƯỚC TỪNG WORKBOOK
    # ------------------------------------------------------------------
    @app.get("/excel", response_class=HTMLResponse)
    def excel_page(
        request: Request,
        q: str = Query(default=""),
        folder: str = Query(default=""),
    ):
        with get_db(cfg.db_path) as conn:
            items, matched_aliases = search_documents(
                conn,
                q=q,
                doc_kind="excel",
                include_long_videos=False,
            )
            # Collect available folder labels for quick filtering
            all_excels, _ = search_documents(conn, doc_kind="excel", include_long_videos=False)
            folder_counts: dict[str, int] = {}
            for e in all_excels:
                lbl = e["collection_label"]
                folder_counts[lbl] = folder_counts.get(lbl, 0) + 1

            if folder.strip():
                items = [e for e in items if e["collection_label"] == folder.strip()]

            # Ensure fresh preview metadata & cached JPEG for each displayed workbook (fast cache hit!)
            for d in items:
                _, meta = ensure_excel_preview(conn, cfg, d)
                d["preview_meta"] = meta

        base_params = {"q": q.strip(), "folder": folder.strip()}
        current_excel_url = _build_query_url("/excel", base_params)

        def excel_url(**overrides: Any) -> str:
            return _build_query_url("/excel", base_params, **overrides)

        return templates.TemplateResponse(
            request,
            "excel.html",
            _base_context(
                request,
                "library",
                library_tab="excel",
                items=items,
                folder_counts=folder_counts,
                q=q,
                folder=folder.strip(),
                matched_aliases=matched_aliases,
                excel_url=excel_url,
                current_excel_url=current_excel_url,
            ),
        )

    @app.get("/documents/{doc_id}/preview")
    def serve_document_preview(request: Request, doc_id: int):
        with get_db(cfg.db_path) as conn:
            doc = get_document_by_id(conn, doc_id)
            if not doc or doc["doc_kind"] != "excel":
                raise HTTPException(status_code=404, detail="Không có ảnh xem trước cho tài liệu này.")
            preview_path, _ = ensure_excel_preview(conn, cfg, doc)
        if not preview_path or not preview_path.is_file():
            raise HTTPException(status_code=404, detail="Tệp Excel hiện tạm thiếu.")
        cache_header = (
            "public, max-age=31536000, immutable"
            if request.query_params.get("v")
            else "no-cache"
        )
        return FileResponse(
            path=preview_path,
            media_type="image/jpeg",
            headers={"Cache-Control": cache_header},
        )

    @app.post("/api/documents/{doc_id}/cover")
    async def upload_document_cover(
        doc_id: int,
        file: UploadFile | None = File(default=None),
        media_id: str = Form(default=""),
        focus: str = Form(default=""),
    ):
        raw_bytes: bytes | None = None
        if file is not None and file.filename:
            raw_bytes = await file.read()
        elif media_id.strip().isdigit():
            mid = int(media_id.strip())
            with get_db(cfg.db_path) as conn:
                mrow = conn.execute(
                    "SELECT id, rel_path, media_type, is_missing FROM media WHERE id = ?",
                    (mid,),
                ).fetchone()
            if not mrow:
                raise HTTPException(status_code=404, detail="Không tìm thấy ảnh/clip đã chọn trong kho.")
            if mrow["media_type"] == "image" and not mrow["is_missing"]:
                src = _resolve_media_file(cfg, mrow["rel_path"])
                raw_bytes = src.read_bytes()
            else:
                poster = _poster_path(cfg, mid)
                if not poster.is_file():
                    raise HTTPException(status_code=404, detail="Clip này chưa có ảnh bìa.")
                raw_bytes = poster.read_bytes()

        with get_db(cfg.db_path) as conn:
            try:
                if raw_bytes is not None:
                    result = save_custom_excel_cover(conn, cfg, doc_id, raw_bytes, focus=focus)
                elif focus.strip():
                    result = update_excel_cover_focus(conn, doc_id, focus)
                else:
                    raise ValueError("Vui lòng chọn ảnh từ máy hoặc từ kho Lụy AKB.")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"ok": True, **result})

    @app.delete("/api/documents/{doc_id}/cover")
    def reset_document_cover(doc_id: int):
        with get_db(cfg.db_path) as conn:
            doc = get_document_by_id(conn, doc_id)
            if not doc or doc["doc_kind"] != "excel":
                raise HTTPException(status_code=404, detail="Không tìm thấy workbook Excel.")
            result = reset_excel_cover_to_auto(conn, cfg, doc)
        return JSONResponse({"ok": True, **result})

    @app.get("/api/media/covers")
    def api_media_covers(
        q: str = Query(default=""),
        limit: int = Query(default=24, ge=1, le=60),
    ):
        with get_db(cfg.db_path) as conn:
            items, _ = search_media(conn, q=q)
        picked: list[dict[str, Any]] = []
        # Show photos first, then videos that have posters
        ordered = sorted(items, key=lambda m: (0 if m["media_type"] == "image" else 1))
        for m in ordered:
            if m.get("is_missing"):
                continue
            if not has_poster_fn(m):
                continue
            picked.append(
                {
                    "id": m["id"],
                    "display_title": m["display_title"],
                    "collection_label": m["collection_label"],
                    "media_type": m["media_type"],
                    "poster_url": poster_url_fn(m),
                    "poster_focus": poster_focus_fn(m),
                }
            )
            if len(picked) >= limit:
                break
        return JSONResponse({"items": picked})

    # ------------------------------------------------------------------
    # 2B. TÀI LIỆU & VIDEO DÀI (DOCUMENTS) + GHI CHÚ KHO (NOTES)
    # ------------------------------------------------------------------
    @app.get("/documents", response_class=HTMLResponse)
    def documents_page(
        request: Request,
        q: str = Query(default=""),
        kind: str = Query(default=""),
    ):
        clean_kind = kind if kind in ("pdf", "excel", "word", "long_video") else ""
        with get_db(cfg.db_path) as conn:
            doc_counts = get_document_counts(conn)
            if clean_kind == "long_video":
                docs_list, matched_aliases = search_documents(
                    conn, q=q, doc_kind="long_video", include_long_videos=True
                )
                long_videos: list[dict[str, Any]] = []
            elif clean_kind in ("pdf", "excel", "word"):
                docs_list, matched_aliases = search_documents(
                    conn, q=q, doc_kind=clean_kind, include_long_videos=False
                )
                long_videos = []
            else:
                docs_list, matched_aliases = search_documents(
                    conn, q=q, doc_kind="", include_long_videos=False
                )
                long_videos, lv_aliases = search_documents(
                    conn, q=q, doc_kind="long_video", include_long_videos=True
                )
                for a in lv_aliases:
                    if a not in matched_aliases:
                        matched_aliases.append(a)

        base_params = {"q": q.strip(), "kind": clean_kind}
        current_docs_url = _build_query_url("/documents", base_params)

        def doc_url(**overrides: Any) -> str:
            return _build_query_url("/documents", base_params, **overrides)

        return templates.TemplateResponse(
            request,
            "documents.html",
            _base_context(
                request,
                "library",
                library_tab="documents",
                docs=docs_list,
                long_videos=long_videos,
                doc_counts=doc_counts,
                q=q,
                kind=clean_kind,
                matched_aliases=matched_aliases,
                doc_url=doc_url,
                current_docs_url=current_docs_url,
            ),
        )

    @app.get("/documents/{doc_id}", response_class=HTMLResponse)
    def document_detail_page(
        request: Request,
        doc_id: int,
        return_to: str = Query(default=""),
    ):
        safe_return = _safe_return_url(return_to, fallback="/documents")
        has_custom_return = bool(return_to.strip()) and safe_return != "/documents"
        with get_db(cfg.db_path) as conn:
            doc = get_document_by_id(conn, doc_id)
            if not doc:
                raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
            # Live disk verification so missing state is accurate immediately
            disk_ok = False
            if not doc["is_missing"]:
                try:
                    _resolve_media_file(cfg, doc["rel_path"])
                    disk_ok = True
                except HTTPException:
                    disk_ok = False
            doc["disk_ok"] = disk_ok
            if doc["doc_kind"] == "excel" and disk_ok:
                _, meta = ensure_excel_preview(conn, cfg, doc)
                doc["preview_meta"] = meta
            else:
                doc["preview_meta"] = {}
        return templates.TemplateResponse(
            request,
            "document_detail.html",
            _base_context(
                request,
                "library",
                library_tab="excel" if doc["doc_kind"] == "excel" else "documents",
                doc=doc,
                return_to=safe_return,
                has_custom_return=has_custom_return,
            ),
        )

    @app.get("/documents/{doc_id}/file")
    def serve_document_file(doc_id: int):
        with get_db(cfg.db_path) as conn:
            doc = get_document_by_id(conn, doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
        file_path = _resolve_media_file(cfg, doc["rel_path"])
        safe_name = doc["filename"].replace('"', "'")
        # RFC 5987 UTF-8 filename* + inline disposition for browser PDF viewing
        disposition = f"inline; filename*=UTF-8''{quote(safe_name)}"
        return FileResponse(
            path=file_path,
            media_type=doc["mime_type"],
            headers={
                "Content-Disposition": disposition,
                "Cache-Control": "private, max-age=3600",
            },
        )

    @app.post("/api/documents/{doc_id}/open")
    def open_document_with_default_app(request: Request, doc_id: int):
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(status_code=403, detail="Chỉ hỗ trợ trên máy cục bộ.")
        with get_db(cfg.db_path) as conn:
            doc = get_document_by_id(conn, doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
        file_path = _resolve_media_file(cfg, doc["rel_path"])
        if sys.platform == "win32" and client_host != "testclient":
            os.startfile(str(file_path))
        return JSONResponse({"ok": True, "action": "open", "path": str(file_path), "filename": doc["filename"]})

    @app.post("/api/documents/{doc_id}/reveal")
    def reveal_document_in_explorer(request: Request, doc_id: int):
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(status_code=403, detail="Chỉ hỗ trợ trên máy cục bộ.")
        with get_db(cfg.db_path) as conn:
            doc = get_document_by_id(conn, doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu.")
        file_path = _resolve_media_file(cfg, doc["rel_path"])
        if sys.platform == "win32" and client_host != "testclient":
            subprocess.Popen(["explorer", "/select,", str(file_path)])
        return JSONResponse({"ok": True, "action": "reveal", "path": str(file_path), "filename": doc["filename"]})

    @app.get("/notes", response_class=HTMLResponse)
    def notes_page(request: Request, q: str = Query(default="")):
        with get_db(cfg.db_path) as conn:
            notes, matched_aliases = list_collection_notes(conn, q=q)
        for n in notes:
            slug = DIR_TO_COLLECTION_SLUG.get(n["dir_rel"], "")
            n["target_url"] = f"/collections/{slug}" if slug else "/library"
        return templates.TemplateResponse(
            request,
            "notes.html",
            _base_context(
                request,
                "library",
                library_tab="notes",
                notes=notes,
                q=q,
                matched_aliases=matched_aliases,
            ),
        )

    # ------------------------------------------------------------------
    # 3. CHI TIẾT MEDIA
    # ------------------------------------------------------------------
    @app.get("/media/{media_id}", response_class=HTMLResponse)
    def media_detail_page(
        request: Request,
        media_id: int,
        return_to: str = Query(default=""),
    ):
        safe_return = _safe_return_url(return_to, fallback="/library")
        has_custom_return = bool(return_to.strip()) and safe_return != "/library"
        with get_db(cfg.db_path) as conn:
            item = get_media_by_id(conn, media_id)
            if not item:
                raise HTTPException(status_code=404, detail="Không tìm thấy media.")
            available_targets = []
            if item["is_missing"]:
                available_targets = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, rel_path, display_title, media_type, size_bytes
                        FROM media
                        WHERE is_missing = 0 AND media_type = ?
                        ORDER BY (CASE WHEN size_bytes = ? THEN 0 ELSE 1 END), mtime_ns DESC
                        """,
                        (item["media_type"], item["size_bytes"]),
                    ).fetchall()
                ]

        all_txts = list_all_txt_files_in_source(cfg.source_dir, cfg.max_file_bytes)
        same_dir_txts = [
            t for t in all_txts if ("" if "/" not in t else t.rsplit("/", 1)[0]) == item["dir_rel"]
        ]
        other_txts = [t for t in all_txts if t not in same_dir_txts]

        return templates.TemplateResponse(
            request,
            "media_detail.html",
            _base_context(
                request,
                "library",
                item=item,
                same_dir_txts=same_dir_txts,
                other_txts=other_txts,
                available_targets=available_targets,
                return_to=safe_return,
                has_custom_return=has_custom_return,
            ),
        )

    # ------------------------------------------------------------------
    # 4. CHI TIẾT BÀI VIẾT
    # ------------------------------------------------------------------
    @app.get("/posts/new", response_class=HTMLResponse)
    def new_post_page(request: Request, media_id: int | None = Query(default=None)):
        prefill_post: dict[str, Any] = {
            "id": None,
            "title": "",
            "summary": "",
            "body": "",
            "saved_notes": "",
            "saved_notes_label": "Ghi chú lưu từ tệp",
            "source_credit": "",
            "source_files": [],
            "collection_label": "",
            "tags_text": "",
            "cover_media_id": None,
            "status": "draft",
            "is_pinned": 0,
            "event_date": "",
            "media_items": [],
        }

        with get_db(cfg.db_path) as conn:
            if media_id is not None:
                m = get_media_by_id(conn, media_id)
                if m:
                    prefill_post["title"] = m["display_title"]
                    prefill_post["collection_label"] = m["collection_label"]
                    prefill_post["tags_text"] = m["tags_text"]
                    prefill_post["cover_media_id"] = m["id"]
                    if m["user_note"]:
                        prefill_post["body"] = m["user_note"]
                    if m["txt_content"]:
                        prefill_post["saved_notes"] = m["txt_content"]
                        prefill_post["source_credit"] = "Ghi chú lưu từ tệp"
                        if m["paired_txt_rel_path"]:
                            prefill_post["source_files"] = [m["paired_txt_rel_path"]]
                    elif m["source_caption"]:
                        prefill_post["saved_notes"] = m["source_caption"]
                        prefill_post["saved_notes_label"] = "Tiêu đề gốc từ tệp"
                    prefill_post["media_items"] = [
                        {
                            **m,
                            "caption": "",
                            "source_txt_rel_path": m["paired_txt_rel_path"] or "",
                        }
                    ]

            all_media = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, display_title, rel_path, collection_label, media_type, size_bytes, is_missing, paired_txt_rel_path FROM media ORDER BY is_missing ASC, mtime_ns DESC"
                ).fetchall()
            ]
            image_media = [m for m in all_media if m["media_type"] == "image" and not m["is_missing"]]

        return templates.TemplateResponse(
            request,
            "post_editor.html",
            _base_context(
                request,
                "compose",
                post=prefill_post,
                all_media=all_media,
                image_media=image_media,
                is_edit=False,
            ),
        )

    @app.get("/posts/{post_id}", response_class=HTMLResponse)
    def post_detail_page(
        request: Request,
        post_id: int,
        return_to: str = Query(default=""),
        return_label: str = Query(default=""),
    ):
        with get_db(cfg.db_path) as conn:
            post = get_post_by_id(conn, post_id)
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết.")
            # Related posts (enriched with cover_media so cards can show real thumbnails evenly!)
            related_rows = conn.execute(
                """
                SELECT p.*
                FROM posts p
                WHERE p.status = 'published' AND p.id != ?
                ORDER BY (CASE WHEN p.collection_label = ? THEN 0 ELSE 1 END), COALESCE(p.published_at, p.updated_at) DESC
                LIMIT 4
                """,
                (post_id, post["collection_label"]),
            ).fetchall()
            from app.services import enrich_post
            related = [enrich_post(conn, dict(r)) for r in related_rows]

        default_back = "/?status=draft" if post["status"] == "draft" else "/"
        safe_return = _safe_return_url(return_to, fallback=default_back)
        back_label = return_label.strip() if (return_to.strip() and return_label.strip()) else (
            "Quay lại bộ sưu tập" if safe_return.startswith("/collections/") else "Nhật ký"
        )

        return templates.TemplateResponse(
            request,
            "post_detail.html",
            _base_context(
                request,
                "home",
                post=post,
                related_posts=related,
                return_to=safe_return,
                return_label=back_label,
            ),
        )

    @app.get("/posts/{post_id}/edit", response_class=HTMLResponse)
    def edit_post_page(request: Request, post_id: int):
        with get_db(cfg.db_path) as conn:
            post = get_post_by_id(conn, post_id)
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết.")
            all_media = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, display_title, rel_path, collection_label, media_type, size_bytes, is_missing, paired_txt_rel_path FROM media ORDER BY is_missing ASC, mtime_ns DESC"
                ).fetchall()
            ]
            image_media = [m for m in all_media if m["media_type"] == "image" and not m["is_missing"]]

        return templates.TemplateResponse(
            request,
            "post_editor.html",
            _base_context(
                request,
                "compose",
                post=post,
                all_media=all_media,
                image_media=image_media,
                is_edit=True,
            ),
        )

    # ------------------------------------------------------------------
    # 5. ĐÃ LƯU (SAVED / FAVORITES)
    # ------------------------------------------------------------------
    @app.get("/saved", response_class=HTMLResponse)
    def saved_page(request: Request, tab: str = Query(default="all")):
        with get_db(cfg.db_path) as conn:
            fav_posts, _ = search_posts(conn, status=None, only_favorite=True)
            fav_media, _ = search_media(conn, only_favorite=True)
        return templates.TemplateResponse(
            request,
            "saved.html",
            _base_context(
                request,
                "saved",
                fav_posts=fav_posts,
                fav_media=fav_media,
                tab=tab,
            ),
        )

    # ------------------------------------------------------------------
    # 6. CÀI ĐẶT & SAO LƯU
    # ------------------------------------------------------------------
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        with get_db(cfg.db_path) as conn:
            oversized = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM documents WHERE doc_kind = 'long_video' ORDER BY is_missing ASC, size_bytes DESC"
                ).fetchall()
            ]
            outside_v1 = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM skipped_files WHERE reason = 'outside_v1' ORDER BY rel_path ASC"
                ).fetchall()
            ]
            unsupported_files = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM skipped_files WHERE reason = 'unsupported_ext' ORDER BY rel_path ASC"
                ).fetchall()
            ]
            collection_notes = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM collection_notes WHERE is_missing = 0 ORDER BY rel_path ASC"
                ).fetchall()
            ]
            manual_links = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT l.media_id, l.txt_rel_path, l.created_at, m.display_title, m.rel_path AS media_rel_path
                    FROM manual_txt_links l
                    JOIN media m ON m.id = l.media_id
                    ORDER BY l.created_at DESC
                    """
                ).fetchall()
            ]
            aliases = get_alias_groups(conn)
            missing_media = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM media WHERE is_missing = 1 ORDER BY rel_path ASC"
                ).fetchall()
            ]
            poster_candidates = get_poster_candidates(conn, cfg.posters_dir, limit=24)
            poster_progress = get_poster_progress(conn, cfg.posters_dir)
            poster_video_total = poster_progress["total_videos"]
            poster_video_ready = poster_progress["ready_videos"]

        backups = []
        if cfg.backups_dir.exists():
            for p in sorted(cfg.backups_dir.glob("*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
                backups.append({"name": p.name, "path": str(p), "size_bytes": p.stat().st_size})

        return templates.TemplateResponse(
            request,
            "settings.html",
            _base_context(
                request,
                "settings",
                oversized=oversized,
                outside_v1=outside_v1,
                unsupported_files=unsupported_files,
                watcher_active=bool(app.state.watcher is not None and cfg.watch_interval_seconds > 0),
                collection_notes=collection_notes,
                manual_links=manual_links,
                aliases=aliases,
                missing_media=missing_media,
                poster_candidates=poster_candidates,
                poster_progress=poster_progress,
                poster_video_total=poster_video_total,
                poster_video_ready=poster_video_ready,
                backups=backups,
                source_accessible=cfg.source_dir.exists() and cfg.source_dir.is_dir(),
            ),
        )

    # ------------------------------------------------------------------
    # ACTION ROUTES (SCAN, POSTS, MEDIA, BACKUP)
    # ------------------------------------------------------------------
    @app.post("/scan")
    def trigger_scan(
        request: Request,
        next_url: str = Form(default="/library"),
    ):
        res = scan_library(cfg, trigger="manual")
        if res.ok and getattr(app.state, "watcher", None) is not None:
            app.state.watcher.prime_baseline()
        accept = request.headers.get("accept", "")
        if "application/json" in accept:
            return JSONResponse(res.to_dict(), status_code=200 if res.ok else 503)

        safe_next = next_url if next_url.startswith("/") else "/library"
        sep = "&" if "?" in safe_next else "?"
        if res.ok:
            extra_parts: list[str] = []
            updates_total = res.updated_count + res.updated_docs
            missing_total = res.missing_count + res.missing_docs
            if updates_total > 0:
                extra_parts.append(f"{updates_total} cập nhật")
            if missing_total > 0:
                extra_parts.append(f"{missing_total} tạm thiếu")
            if res.oversized_count > 0:
                extra_parts.append(f"{res.oversized_count} video dài")
            if res.unsupported_ext_count > 0:
                extra_parts.append(f"{res.unsupported_ext_count} định dạng chưa hỗ trợ")
            suffix = f" ({', '.join(extra_parts)})" if extra_parts else ""
            if res.total_new_all > 0:
                msg = f"Đã quét xong ({res.duration_ms} ms): {res.change_summary_vi}{suffix}."
            else:
                msg = (
                    f"Đã quét xong ({res.duration_ms} ms): chưa có tệp mới · "
                    f"{res.total_media} media khả dụng{suffix}."
                )
            return RedirectResponse(f"{safe_next}{sep}msg={quote(msg)}&kind=ok", status_code=303)
        msg = f"Quét thất bại (giữ nguyên danh mục cũ): {res.error}"
        return RedirectResponse(f"{safe_next}{sep}msg={quote(msg)}&kind=error", status_code=303)

    @app.get("/api/changes")
    def api_changes(since: int = Query(default=0, ge=0)):
        with get_db(cfg.db_path) as conn:
            ev_id_row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'last_change_event_id'"
            ).fetchone()
            ev_json_row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'last_change_event'"
            ).fetchone()
            err_row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'last_scan_error'"
            ).fetchone()
        ev_id = int(ev_id_row["value"]) if ev_id_row and str(ev_id_row["value"]).isdigit() else 0
        event = None
        if ev_json_row and ev_json_row["value"]:
            try:
                event = json.loads(ev_json_row["value"])
            except Exception:
                event = None
        scan_error = (err_row["value"] or "").strip() if err_row else ""
        return JSONResponse(
            {
                "event_id": ev_id,
                "has_new": bool(ev_id > since and event is not None),
                "event": event if ev_id > since else None,
                "scan_error": scan_error,
                "watch_interval_seconds": cfg.watch_interval_seconds,
            }
        )

    @app.post("/posts/save")
    async def save_post_route(request: Request):
        form = await request.form()
        raw_post_id = str(form.get("post_id") or "").strip()
        post_id = int(raw_post_id) if raw_post_id.isdigit() else None

        title = str(form.get("title") or "")
        summary = str(form.get("summary") or "")
        body = str(form.get("body") or "")
        saved_notes = str(form.get("saved_notes") or "")
        saved_notes_label = str(form.get("saved_notes_label") or "Ghi chú lưu từ tệp")
        source_credit = str(form.get("source_credit") or "")
        collection_label = str(form.get("collection_label") or "")
        tags_text = str(form.get("tags_text") or "")
        event_date = str(form.get("event_date") or "")
        action = str(form.get("action") or "draft")
        status = "published" if action == "publish" else "draft"
        is_pinned = str(form.get("is_pinned") or "") in ("1", "true", "on")

        raw_cover = str(form.get("cover_media_id") or "").strip()
        cover_media_id = int(raw_cover) if raw_cover.isdigit() else None

        raw_source_files = str(form.get("source_files_text") or "").strip()
        source_files = [ln.strip() for ln in raw_source_files.splitlines() if ln.strip()]

        media_ids = form.getlist("media_id")
        media_captions = form.getlist("media_caption")
        media_sources = form.getlist("media_source_txt")

        entries: list[dict[str, Any]] = []
        for idx, raw_mid in enumerate(media_ids):
            mid_str = str(raw_mid).strip()
            if not mid_str.isdigit():
                continue
            cap = str(media_captions[idx]) if idx < len(media_captions) else ""
            stxt = str(media_sources[idx]) if idx < len(media_sources) else ""
            entries.append(
                {
                    "media_id": int(mid_str),
                    "caption": cap,
                    "source_txt_rel_path": stxt,
                }
            )

        with get_db(cfg.db_path) as conn:
            saved_id = save_post(
                conn,
                post_id=post_id,
                title=title,
                summary=summary,
                body=body,
                saved_notes=saved_notes,
                saved_notes_label=saved_notes_label,
                source_credit=source_credit,
                source_files=source_files,
                collection_label=collection_label,
                tags_text=tags_text,
                cover_media_id=cover_media_id,
                status=status,
                is_pinned=is_pinned,
                event_date=event_date,
                media_entries=entries,
                user_edited=True,
            )

        msg = "Đã đưa bài lên Nhật ký." if status == "published" else "Đã lưu bản nháp."
        return RedirectResponse(f"/posts/{saved_id}?msg={quote(msg)}&kind=ok", status_code=303)

    @app.post("/posts/{post_id}/favorite")
    def toggle_post_favorite(
        request: Request,
        post_id: int,
        next_url: str = Form(default=""),
    ):
        with get_db(cfg.db_path) as conn:
            row = conn.execute("SELECT is_favorite FROM posts WHERE id = ?", (post_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết.")
            new_val = 0 if row["is_favorite"] else 1
            conn.execute("UPDATE posts SET is_favorite = ? WHERE id = ?", (new_val, post_id))
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"id": post_id, "is_favorite": bool(new_val)})
        target = next_url if next_url.startswith("/") else f"/posts/{post_id}"
        return RedirectResponse(target, status_code=303)

    @app.post("/posts/{post_id}/pin")
    def toggle_post_pin(
        request: Request,
        post_id: int,
        next_url: str = Form(default=""),
    ):
        with get_db(cfg.db_path) as conn:
            row = conn.execute("SELECT is_pinned, status FROM posts WHERE id = ?", (post_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết.")
            new_val = 0 if row["is_pinned"] else 1
            if new_val == 1:
                conn.execute("UPDATE posts SET is_pinned = 0 WHERE is_pinned = 1")
                conn.execute("UPDATE posts SET is_pinned = 1, status = 'published' WHERE id = ?", (post_id,))
            else:
                conn.execute("UPDATE posts SET is_pinned = 0 WHERE id = ?", (post_id,))
        target = next_url if next_url.startswith("/") else f"/posts/{post_id}"
        return RedirectResponse(target, status_code=303)

    @app.post("/posts/{post_id}/delete")
    def delete_post_route(post_id: int):
        with get_db(cfg.db_path) as conn:
            conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        return RedirectResponse(f"/?msg={quote('Đã xóa bài viết (tệp gốc trên Drive không bị ảnh hưởng).')}&kind=ok", status_code=303)

    @app.post("/media/{media_id}/favorite")
    def toggle_media_favorite(
        request: Request,
        media_id: int,
        next_url: str = Form(default=""),
    ):
        with get_db(cfg.db_path) as conn:
            row = conn.execute("SELECT is_favorite FROM media WHERE id = ?", (media_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy media.")
            new_val = 0 if row["is_favorite"] else 1
            conn.execute("UPDATE media SET is_favorite = ? WHERE id = ?", (new_val, media_id))
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"id": media_id, "is_favorite": bool(new_val)})
        target = next_url if next_url.startswith("/") else f"/media/{media_id}"
        return RedirectResponse(target, status_code=303)

    @app.post("/media/{media_id}/edit")
    def edit_media_route(
        media_id: int,
        display_title: str = Form(default=""),
        user_note: str = Form(default=""),
        tags_text: str = Form(default=""),
    ):
        with get_db(cfg.db_path) as conn:
            try:
                update_media_metadata(conn, media_id, display_title, user_note, tags_text)
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        return RedirectResponse(
            f"/media/{media_id}?msg={quote('Đã lưu thông tin clip trong ứng dụng.')}&kind=ok",
            status_code=303,
        )

    @app.post("/media/{media_id}/pair-txt")
    def pair_txt_route(
        media_id: int,
        txt_rel_path: str = Form(default=""),
    ):
        with get_db(cfg.db_path) as conn:
            try:
                set_manual_txt_link(conn, cfg, media_id, txt_rel_path)
            except ValueError as exc:
                return RedirectResponse(
                    f"/media/{media_id}?msg={quote(str(exc))}&kind=error",
                    status_code=303,
                )
        msg = "Đã lưu liên kết TXT thủ công (sẽ được giữ qua các lần quét sau)." if txt_rel_path.strip() else "Đã gỡ liên kết TXT thủ công."
        return RedirectResponse(f"/media/{media_id}?msg={quote(msg)}&kind=ok", status_code=303)

    @app.post("/media/{media_id}/relink")
    def relink_media_route(
        media_id: int,
        target_media_id: str = Form(default=""),
        new_rel_path: str = Form(default=""),
    ):
        t_id = int(target_media_id) if target_media_id.strip().isdigit() else None
        with get_db(cfg.db_path) as conn:
            try:
                relink_missing_media(
                    conn,
                    cfg,
                    media_id,
                    target_media_id=t_id,
                    new_rel_path=new_rel_path,
                )
            except ValueError as exc:
                return RedirectResponse(
                    f"/media/{media_id}?msg={quote(str(exc))}&kind=error",
                    status_code=303,
                )
        return RedirectResponse(
            f"/media/{media_id}?msg={quote('Đã gắn lại tệp thành công và giữ nguyên mọi bài viết/ghi chú.')}&kind=ok",
            status_code=303,
        )

    @app.post("/seed")
    def seed_route(next_url: str = Form(default="/settings")):
        with get_db(cfg.db_path) as conn:
            stats = seed_initial_posts(conn)
        safe_next = next_url if next_url.startswith("/") else "/settings"
        sep = "&" if "?" in safe_next else "?"
        msg = f"Đã nạp bài mẫu: +{stats['created']} bài mới, bỏ qua {stats['skipped']} bài đã có/đã sửa."
        return RedirectResponse(f"{safe_next}{sep}msg={quote(msg)}&kind=ok", status_code=303)

    @app.post("/backup")
    def backup_route(request: Request, next_url: str = Form(default="/settings")):
        dest = create_sqlite_backup(cfg.db_path, cfg.backups_dir, label="manual")
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"ok": True, "path": str(dest), "filename": dest.name})
        safe_next = next_url if next_url.startswith("/") else "/settings"
        sep = "&" if "?" in safe_next else "?"
        msg = f"Đã tạo bản sao lưu nhất quán: {dest.name}"
        return RedirectResponse(f"{safe_next}{sep}msg={quote(msg)}&kind=ok", status_code=303)

    # ------------------------------------------------------------------
    # MEDIA STREAMING, POSTERS & JSON HELPERS
    # ------------------------------------------------------------------
    @app.get("/media/{media_id}/file")
    def serve_media_file(media_id: int):
        with get_db(cfg.db_path) as conn:
            row = conn.execute(
                "SELECT rel_path, mime_type, filename FROM media WHERE id = ?", (media_id,)
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi media.")
        file_path = _resolve_media_file(cfg, row["rel_path"])
        return FileResponse(
            path=file_path,
            media_type=row["mime_type"],
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/media/{media_id}/poster")
    def serve_media_poster(request: Request, media_id: int):
        with get_db(cfg.db_path) as conn:
            row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Không tìm thấy media.")
        item = dict(row)
        poster = _poster_path(cfg, media_id)
        if not poster.is_file() and item["media_type"] == "image":
            poster = _ensure_image_poster(cfg, item)
        if not poster or not poster.is_file():
            raise HTTPException(status_code=404, detail="Chưa có ảnh xem trước.")
        cache_header = (
            "public, max-age=31536000, immutable"
            if request.query_params.get("v")
            else "no-cache"
        )
        return FileResponse(
            path=poster,
            media_type="image/jpeg",
            headers={"Cache-Control": cache_header},
        )

    @app.get("/api/posters/progress")
    def api_poster_progress():
        with get_db(cfg.db_path) as conn:
            prog = get_poster_progress(conn, cfg.posters_dir)
        return JSONResponse(prog)

    @app.get("/api/posters/candidates")
    def api_poster_candidates(
        limit: int = Query(default=15, ge=1, le=50),
        mode: str = Query(default="pending"),
    ):
        clean_mode = "failed" if mode == "failed" else "pending"
        with get_db(cfg.db_path) as conn:
            items = get_poster_candidates(conn, cfg.posters_dir, limit=limit, mode=clean_mode)
            prog = get_poster_progress(conn, cfg.posters_dir)
        return JSONResponse(
            {
                "mode": clean_mode,
                "progress": prog,
                "items": [
                    {
                        "id": m["id"],
                        "display_title": m["display_title"],
                        "collection_label": m["collection_label"],
                        "file_url": f"/media/{m['id']}/file",
                        "size_fmt": format_size(m["size_bytes"]),
                    }
                    for m in items
                ],
            }
        )

    @app.post("/api/media/{media_id}/poster-error")
    def report_media_poster_error(
        media_id: int,
        code: str = Form(default="decode_error"),
    ):
        with get_db(cfg.db_path) as conn:
            row = conn.execute("SELECT id FROM media WHERE id = ?", (media_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy media.")
            recorded = record_poster_failure(conn, cfg.posters_dir, media_id, error_code=code)
            prog = get_poster_progress(conn, cfg.posters_dir)
        return JSONResponse({"ok": True, "recorded": recorded, "code": code, "progress": prog})

    @app.post("/api/media/{media_id}/poster")
    async def upload_media_poster(
        media_id: int,
        file: UploadFile = File(...),
        source: str = Form(default="manual"),
        focus: str = Form(default=""),
    ):
        clean_source = "auto" if source.strip().lower() == "auto" else "manual"
        with get_db(cfg.db_path) as conn:
            row = conn.execute(
                "SELECT id, media_type, poster_source, poster_version, poster_focus FROM media WHERE id = ?",
                (media_id,),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Không tìm thấy media.")

        dest = _poster_path(cfg, media_id)
        # Strict precedence: auto capture NEVER overwrites an existing manual, legacy, or auto poster
        if clean_source == "auto" and dest.is_file():
            return JSONResponse(
                {
                    "ok": True,
                    "skipped": True,
                    "reason": "existing_poster",
                    "poster_source": row["poster_source"] or "legacy",
                    "poster_version": int(row["poster_version"] or 0),
                    "poster_url": f"/media/{media_id}/poster?v={int(row['poster_version'] or 0)}",
                }
            )

        raw = await file.read()
        if len(raw) > 3 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Ảnh poster quá lớn.")
        try:
            with Image.open(io.BytesIO(raw)) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                # Reject pure-black / flat fade-in frames for automatic captures
                if clean_source == "auto":
                    stat = ImageStat.Stat(im.convert("L"))
                    if stat.mean[0] < 12.0 and stat.stddev[0] < 8.0:
                        return JSONResponse(
                            {"ok": False, "skipped": True, "reason": "dark_frame"},
                            status_code=200,
                        )
                is_portrait = im.height > im.width
                im.thumbnail((960, 960), Image.Resampling.LANCZOS)
                dest.parent.mkdir(parents=True, exist_ok=True)
                im.save(dest, format="JPEG", quality=86, optimize=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Ảnh không hợp lệ: {exc}") from exc

        resolved_focus = (
            validate_poster_focus(focus)
            if focus.strip()
            else ("50% 20%" if is_portrait else "50% 35%")
        )
        with get_db(cfg.db_path) as conn:
            new_ver = update_media_poster_meta(
                conn, media_id, source=clean_source, focus=resolved_focus
            )
        return JSONResponse(
            {
                "ok": True,
                "skipped": False,
                "poster_url": f"/media/{media_id}/poster?v={new_ver}",
                "poster_version": new_ver,
                "poster_source": clean_source,
                "poster_focus": resolved_focus,
            }
        )

    @app.post("/api/media/{media_id}/reveal")
    def reveal_media_in_explorer(request: Request, media_id: int):
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(status_code=403, detail="Chỉ hỗ trợ trên máy cục bộ.")
        with get_db(cfg.db_path) as conn:
            row = conn.execute("SELECT rel_path FROM media WHERE id = ?", (media_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Không tìm thấy media.")
        file_path = _resolve_media_file(cfg, row["rel_path"])
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", str(file_path)])
        return JSONResponse({"ok": True, "path": str(file_path)})

    @app.get("/api/media/search")
    def api_media_search(q: str = Query(default=""), limit: int = Query(default=25, le=100)):
        with get_db(cfg.db_path) as conn:
            items, matched_aliases = search_media(conn, q=q)
        compact = [
            {
                "id": m["id"],
                "display_title": m["display_title"],
                "filename": m["filename"],
                "rel_path": m["rel_path"],
                "collection_label": m["collection_label"],
                "media_type": m["media_type"],
                "size_fmt": format_size(m["size_bytes"]),
                "is_missing": bool(m["is_missing"]),
                "paired_txt_rel_path": m["paired_txt_rel_path"] or "",
                "txt_preview": (m["txt_content"] or "")[:240],
                "txt_content": m["txt_content"] or "",
            }
            for m in items[:limit]
        ]
        return JSONResponse({"items": compact, "matched_aliases": matched_aliases})

    @app.get("/health")
    def health():
        return {"ok": True, "source_dir": str(cfg.source_dir), "db_path": str(cfg.db_path)}

    return app


app = create_app()
