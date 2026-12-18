from __future__ import annotations

import io
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import openpyxl
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.config import AppConfig
from app.services import validate_poster_focus

PREVIEW_W = 960
PREVIEW_H = 600
MAX_SHEETS_INSPECT = 12
MAX_ROWS_SCAN = 480
MAX_PREVIEW_ROWS = 8
MAX_PREVIEW_COLS = 5

# Magazine-matched palette (Warm Cream, Night Navy, Wine Rose)
BG_CREAM = (250, 246, 240)
CARD_IVORY = (255, 253, 249)
HEADER_NAVY = (27, 40, 64)
ACCENT_WINE = (155, 59, 82)
ACCENT_SOFT = (246, 231, 235)
INK_DARK = (22, 32, 51)
INK_SOFT = (66, 78, 98)
INK_MUTED = (116, 126, 144)
GRID_LINE = (224, 215, 201)
ROW_ALT = (247, 242, 234)
TABLE_HEAD_BG = (237, 230, 218)


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "calibrib.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "calibri.ttf"]
    )
    for name in candidates:
        fp = win_fonts / name
        if fp.is_file():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _parse_rgb_hex(cell: Any) -> tuple[int, int, int] | None:
    try:
        fill = cell.fill
        if not fill or not fill.fill_type or fill.fill_type == "none":
            return None
        fg = fill.fgColor
        if not fg or fg.type != "rgb" or not fg.rgb:
            return None
        rgb_str = str(fg.rgb).upper()
        if len(rgb_str) == 8:
            rgb_str = rgb_str[2:]
        if len(rgb_str) != 6 or rgb_str in ("000000", "FFFFFF"):
            return None
        r, g, b = int(rgb_str[0:2], 16), int(rgb_str[2:4], 16), int(rgb_str[4:6], 16)
        # Soften saturated Excel fills slightly toward ivory so dark text stays legible
        r = int(r * 0.55 + 255 * 0.45)
        g = int(g * 0.55 + 253 * 0.45)
        b = int(b * 0.55 + 249 * 0.45)
        return (r, g, b)
    except Exception:
        return None


def _fmt_cell_value(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f"{val:.2f}".rstrip("0").rstrip(".")
    s = str(val).replace("\r", " ").replace("\n", " ").strip()
    return " ".join(s.split())


def _truncate_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_px: int) -> str:
    if not text:
        return ""
    if draw.textlength(text, font=font) <= max_px:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid] + "…", font=font) <= max_px:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + "…") if lo > 0 else "…"


def extract_workbook_sample(file_path: Path) -> dict[str, Any]:
    """
    Safely read a bounded preview sample from an Excel workbook using openpyxl read_only=True, data_only=True.
    Picks the most representative data sheet (avoiding empty or 1-line placeholder sheets).
    """
    ext = file_path.suffix.lower()
    if ext == ".xls":
        return {
            "status": "unsupported_xls",
            "status_label": "Định dạng .xls cũ (mở bằng Excel để xem)",
            "sheet_count": 0,
            "sheet_name": "",
            "sheet_names": [],
            "grid": [],
        }

    wb = None
    try:
        wb = openpyxl.load_workbook(str(file_path), read_only=True, data_only=True)
        sheet_names = list(wb.sheetnames)
        sheet_count = len(sheet_names)
        if sheet_count == 0:
            return {
                "status": "empty",
                "status_label": "Workbook chưa có sheet nào",
                "sheet_count": 0,
                "sheet_name": "",
                "sheet_names": [],
                "grid": [],
            }

        best_candidate: dict[str, Any] | None = None
        for sname in sheet_names[:MAX_SHEETS_INSPECT]:
            ws = wb[sname]
            header_row: list[tuple[str, tuple[int, int, int] | None]] | None = None
            rich_rows: list[list[tuple[str, tuple[int, int, int] | None]]] = []
            single_rows: list[list[tuple[str, tuple[int, int, int] | None]]] = []
            max_cols_seen = 0
            non_empty_total = 0

            for row_idx, row in enumerate(
                ws.iter_rows(min_row=1, max_row=MAX_ROWS_SCAN, max_col=MAX_PREVIEW_COLS + 2)
            ):
                cells = [(_fmt_cell_value(c.value), _parse_rgb_hex(c)) for c in row]
                # Trim trailing empty cells
                while cells and not cells[-1][0] and cells[-1][1] is None:
                    cells.pop()
                non_empty_vals = [txt for txt, _ in cells if txt]
                if not non_empty_vals:
                    continue

                non_empty_total += 1
                max_cols_seen = max(max_cols_seen, min(len(cells), MAX_PREVIEW_COLS))
                clipped = cells[:MAX_PREVIEW_COLS]

                if header_row is None and row_idx <= 3 and len(non_empty_vals) >= 2:
                    header_row = clipped
                elif len(non_empty_vals) >= 2:
                    if len(rich_rows) < MAX_PREVIEW_ROWS:
                        rich_rows.append(clipped)
                else:
                    if len(single_rows) < MAX_PREVIEW_ROWS:
                        single_rows.append(clipped)

                if header_row is not None and len(rich_rows) >= MAX_PREVIEW_ROWS:
                    break

            # Assemble preview grid: header + rich multi-column rows (fallback to single-column rows)
            grid: list[list[tuple[str, tuple[int, int, int] | None]]] = []
            if header_row:
                grid.append(header_row)
            grid.extend(rich_rows[: MAX_PREVIEW_ROWS - len(grid)])
            if len(grid) < 3 and single_rows:
                grid.extend(single_rows[: MAX_PREVIEW_ROWS - len(grid)])

            # Score sheet representativeness (prefer structured multi-column tables over 1-cell notes)
            low_name = sname.strip().lower()
            is_note_sheet = low_name in ("note", "notes", "chú thích", "sheet1")
            score = (
                len(rich_rows) * 18
                + (25 if header_row else 0)
                + max_cols_seen * 10
                + min(non_empty_total, 20)
                - (22 if is_note_sheet else 0)
            )
            cand = {
                "sheet_name": sname,
                "score": score,
                "grid": grid,
                "cols": max(1, min(max_cols_seen, MAX_PREVIEW_COLS)),
                "has_header": header_row is not None,
                "non_empty_total": non_empty_total,
            }
            if best_candidate is None or cand["score"] > best_candidate["score"]:
                best_candidate = cand

        if not best_candidate or best_candidate["non_empty_total"] == 0:
            first_sheet = sheet_names[0]
            return {
                "status": "empty",
                "status_label": f"Sheet “{first_sheet}” hiện đang trống",
                "sheet_count": sheet_count,
                "sheet_name": first_sheet,
                "sheet_names": sheet_names[:10],
                "grid": [],
            }

        return {
            "status": "ok",
            "status_label": "Có bảng dữ liệu",
            "sheet_count": sheet_count,
            "sheet_name": best_candidate["sheet_name"],
            "sheet_names": sheet_names[:10],
            "grid": best_candidate["grid"],
            "cols": best_candidate["cols"],
            "has_header": best_candidate["has_header"],
        }
    except Exception:
        return {
            "status": "corrupt",
            "status_label": "Không đọc được nội dung bảng (.xlsx lỗi hoặc đang khóa)",
            "sheet_count": 0,
            "sheet_name": "",
            "sheet_names": [],
            "grid": [],
        }
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass


def render_workbook_preview_image(
    dest_path: Path,
    *,
    title: str,
    folder_label: str,
    filename: str,
    sample: dict[str, Any],
) -> None:
    """Render a crisp editorial workbook thumbnail JPEG into dest_path."""
    im = Image.new("RGB", (PREVIEW_W, PREVIEW_H), BG_CREAM)
    draw = ImageDraw.Draw(im)

    f_kicker = _load_font(20, bold=True)
    f_title = _load_font(28, bold=True)
    f_tab = _load_font(19, bold=True)
    f_head = _load_font(19, bold=True)
    f_cell = _load_font(18, bold=False)
    f_small = _load_font(17, bold=False)

    # Outer editorial card frame
    pad = 26
    draw.rounded_rectangle(
        [pad, pad, PREVIEW_W - pad, PREVIEW_H - pad],
        radius=16,
        fill=CARD_IVORY,
        outline=GRID_LINE,
        width=2,
    )

    # Top bar (Night Navy strip)
    top_h = 84
    draw.rounded_rectangle(
        [pad, pad, PREVIEW_W - pad, pad + top_h],
        radius=16,
        fill=HEADER_NAVY,
    )
    # Square off bottom corners of header strip
    draw.rectangle([pad, pad + top_h - 16, PREVIEW_W - pad, pad + top_h], fill=HEADER_NAVY)

    # Folder kicker + Title inside top bar
    kicker_txt = f"EXCEL  ·  {folder_label.upper()}"
    draw.text((pad + 24, pad + 14), _truncate_text(draw, kicker_txt, f_kicker, 560), fill=(214, 222, 236), font=f_kicker)
    draw.text((pad + 24, pad + 40), _truncate_text(draw, title, f_title, 640), fill=(255, 250, 243), font=f_title)

    # Sheet count badge on right of header
    sheet_count = int(sample.get("sheet_count") or 0)
    sheet_name = sample.get("sheet_name") or ""
    if sheet_count > 0:
        badge_txt = f"{sheet_count} sheet"
        bw = int(draw.textlength(badge_txt, font=f_tab)) + 28
        bx1 = PREVIEW_W - pad - 22
        bx0 = bx1 - bw
        draw.rounded_rectangle([bx0, pad + 24, bx1, pad + 60], radius=18, fill=ACCENT_WINE)
        draw.text((bx0 + 14, pad + 30), badge_txt, fill=(255, 255, 255), font=f_tab)

    body_x0 = pad + 24
    body_x1 = PREVIEW_W - pad - 24
    body_y0 = pad + top_h + 18
    body_y1 = PREVIEW_H - pad - 22

    status = sample.get("status", "empty")
    grid = sample.get("grid") or []

    if status == "ok" and grid:
        # Sheet tab strip
        tab_label = f"Sheet: {sheet_name}"
        tw = min(int(draw.textlength(tab_label, font=f_tab)) + 26, body_x1 - body_x0)
        draw.rounded_rectangle([body_x0, body_y0, body_x0 + tw, body_y0 + 34], radius=8, fill=ACCENT_SOFT, outline=(230, 198, 206))
        draw.text((body_x0 + 13, body_y0 + 6), _truncate_text(draw, tab_label, f_tab, tw - 20), fill=ACCENT_WINE, font=f_tab)

        # Mini spreadsheet table
        tbl_y0 = body_y0 + 46
        tbl_y1 = body_y1
        cols = max(1, min(int(sample.get("cols") or len(grid[0])), MAX_PREVIEW_COLS))
        rows_to_draw = grid[:MAX_PREVIEW_ROWS]
        num_rows = len(rows_to_draw)
        row_h = max(36, min(48, (tbl_y1 - tbl_y0) // max(num_rows, 1)))

        # Column widths (first column narrower if looks like numeric/STT/episode col)
        total_w = body_x1 - body_x0
        first_col_narrow = cols >= 3 and all(len(r[0][0]) <= 6 for r in rows_to_draw[1:4] if r)
        if cols == 1:
            col_widths = [total_w]
        elif first_col_narrow:
            w0 = int(total_w * 0.13)
            rem = (total_w - w0) // (cols - 1)
            col_widths = [w0] + [rem] * (cols - 1)
            col_widths[-1] += total_w - sum(col_widths)
        else:
            w_each = total_w // cols
            col_widths = [w_each] * cols
            col_widths[-1] += total_w - sum(col_widths)

        has_header = bool(sample.get("has_header"))
        for r_idx, row_cells in enumerate(rows_to_draw):
            ry0 = tbl_y0 + r_idx * row_h
            ry1 = min(ry0 + row_h, tbl_y1)
            if ry0 >= tbl_y1 - 8:
                break
            cx = body_x0
            for c_idx in range(cols):
                cw = col_widths[c_idx]
                txt, fill_rgb = row_cells[c_idx] if c_idx < len(row_cells) else ("", None)
                if fill_rgb:
                    bg = fill_rgb
                elif r_idx == 0 and has_header:
                    bg = TABLE_HEAD_BG
                elif r_idx % 2 == 1:
                    bg = ROW_ALT
                else:
                    bg = CARD_IVORY

                draw.rectangle([cx, ry0, cx + cw, ry1], fill=bg, outline=GRID_LINE, width=1)
                font_use = f_head if (r_idx == 0 and has_header) else f_cell
                color_use = INK_DARK if (r_idx == 0 and has_header) else INK_SOFT
                clipped_txt = _truncate_text(draw, txt, font_use, cw - 16)
                draw.text((cx + 8, ry0 + (row_h - 22) // 2), clipped_txt, fill=color_use, font=font_use)
                cx += cw

        # Outer border of table
        actual_h = min(num_rows * row_h, tbl_y1 - tbl_y0)
        draw.rectangle([body_x0, tbl_y0, body_x1, tbl_y0 + actual_h], outline=(196, 184, 166), width=2)
    else:
        # Clean editorial fallback cover for empty / .xls / corrupt workbook
        box_y0 = body_y0 + 18
        box_y1 = body_y1 - 16
        draw.rounded_rectangle(
            [body_x0, box_y0, body_x1, box_y1],
            radius=12,
            fill=BG_CREAM,
            outline=GRID_LINE,
            width=2,
        )
        # Decorative subtle empty grid lines
        for gx in range(body_x0 + 180, body_x1 - 40, 180):
            draw.line([(gx, box_y0 + 16), (gx, box_y1 - 16)], fill=(236, 229, 218), width=1)
        for gy in range(box_y0 + 68, box_y1 - 24, 58):
            draw.line([(body_x0 + 24, gy), (body_x1 - 24, gy)], fill=(236, 229, 218), width=1)

        if sheet_name:
            tab_txt = f"Sheet: {sheet_name}"
            tw = int(draw.textlength(tab_txt, font=f_tab)) + 26
            draw.rounded_rectangle([body_x0 + 28, box_y0 + 28, body_x0 + 28 + tw, box_y0 + 64], radius=8, fill=ACCENT_SOFT)
            draw.text((body_x0 + 41, box_y0 + 35), tab_txt, fill=ACCENT_WINE, font=f_tab)

        status_msg = sample.get("status_label") or "Sheet trống — chưa có dữ liệu"
        draw.text((body_x0 + 28, box_y0 + 112), _truncate_text(draw, status_msg, f_title, body_x1 - body_x0 - 56), fill=INK_DARK, font=f_title)
        draw.text((body_x0 + 28, box_y0 + 162), _truncate_text(draw, f"Tệp: {filename}", f_small, body_x1 - body_x0 - 56), fill=INK_MUTED, font=f_small)
        draw.text((body_x0 + 28, box_y0 + 198), "Bấm “Mở tệp gốc” để xem hoặc ghi chú trực tiếp trong Excel.", fill=INK_SOFT, font=f_small)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest_path, format="JPEG", quality=86, optimize=True)


def custom_excel_cover_path(config: AppConfig, doc_id: int) -> Path:
    """Persistent path (outside disposable cache) for user-chosen workbook cover images."""
    return config.covers_dir / f"doc_{doc_id}.jpg"


def save_custom_excel_cover(
    conn: sqlite3.Connection,
    config: AppConfig,
    doc_id: int,
    raw_bytes: bytes,
    *,
    focus: str = "",
) -> dict[str, Any]:
    """Validate, optimize, and save a user-selected cover image for an Excel document."""
    if not raw_bytes:
        raise ValueError("Tệp ảnh rỗng.")
    if len(raw_bytes) > 12 * 1024 * 1024:
        raise ValueError("Ảnh quá lớn (tối đa 12 MB).")

    row = conn.execute(
        "SELECT id, doc_kind, preview_version FROM documents WHERE id = ?", (doc_id,)
    ).fetchone()
    if not row or row["doc_kind"] != "excel":
        raise ValueError("Không tìm thấy workbook Excel.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode != "RGB":
                im = im.convert("RGB")
            is_portrait = im.height > im.width
            im.thumbnail((1200, 900), Image.Resampling.LANCZOS)
            dest = custom_excel_cover_path(config, doc_id)
            dest.parent.mkdir(parents=True, exist_ok=True)
            im.save(dest, format="JPEG", quality=88, optimize=True)
    except Exception as exc:
        raise ValueError(f"Tệp ảnh không hợp lệ: {exc}") from exc

    resolved_focus = (
        validate_poster_focus(focus)
        if focus.strip()
        else ("50% 20%" if is_portrait else "50% 35%")
    )
    new_ver = int(row["preview_version"] or 0) + 1
    conn.execute(
        """
        UPDATE documents
        SET preview_source = 'custom', preview_focus = ?, preview_version = ?
        WHERE id = ?
        """,
        (resolved_focus, new_ver, doc_id),
    )
    return {
        "preview_url": f"/documents/{doc_id}/preview?v={new_ver}",
        "preview_version": new_ver,
        "preview_source": "custom",
        "preview_focus": resolved_focus,
    }


def update_excel_cover_focus(
    conn: sqlite3.Connection,
    doc_id: int,
    focus: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT id, doc_kind, preview_source, preview_version FROM documents WHERE id = ?",
        (doc_id,),
    ).fetchone()
    if not row or row["doc_kind"] != "excel":
        raise ValueError("Không tìm thấy workbook Excel.")
    resolved_focus = validate_poster_focus(focus)
    conn.execute(
        "UPDATE documents SET preview_focus = ? WHERE id = ?",
        (resolved_focus, doc_id),
    )
    ver = int(row["preview_version"] or 1)
    return {
        "preview_url": f"/documents/{doc_id}/preview?v={ver}",
        "preview_version": ver,
        "preview_source": row["preview_source"] or "auto",
        "preview_focus": resolved_focus,
    }


def reset_excel_cover_to_auto(
    conn: sqlite3.Connection,
    config: AppConfig,
    doc: dict[str, Any],
) -> dict[str, Any]:
    """Remove custom cover and restore the auto-generated Excel table preview."""
    doc_id = int(doc["id"])
    custom_path = custom_excel_cover_path(config, doc_id)
    if custom_path.is_file():
        try:
            custom_path.unlink()
        except OSError:
            pass

    new_ver = int(doc.get("preview_version") or 0) + 1
    conn.execute(
        """
        UPDATE documents
        SET preview_source = 'auto', preview_focus = '50% 0%', preview_version = ?, preview_mtime_ns = 0
        WHERE id = ?
        """,
        (new_ver, doc_id),
    )
    doc["preview_source"] = "auto"
    doc["preview_focus"] = "50% 0%"
    doc["preview_version"] = new_ver
    doc["preview_mtime_ns"] = 0

    ensure_excel_preview(conn, config, doc)
    final_ver = int(doc.get("preview_version") or new_ver)
    return {
        "preview_url": f"/documents/{doc_id}/preview?v={final_ver}",
        "preview_version": final_ver,
        "preview_source": "auto",
        "preview_focus": "50% 0%",
    }


def ensure_excel_preview(
    conn: sqlite3.Connection,
    config: AppConfig,
    doc: dict[str, Any],
) -> tuple[Path | None, dict[str, Any]]:
    """
    Ensure cached preview JPEG & metadata exist and are fresh for this Excel document.
    - If the user has chosen a custom cover image, preserve and serve it even when the workbook edits or rescans.
    - Metadata (sheet names/counts) still refreshes selectively when (size_bytes, mtime_ns) changes.
    """
    doc_id = int(doc["id"])
    dest = config.excel_previews_dir / f"{doc_id}.jpg"
    custom_dest = custom_excel_cover_path(config, doc_id)
    has_custom = (
        (doc.get("preview_source") or "auto") == "custom"
        and custom_dest.is_file()
        and custom_dest.stat().st_size > 0
    )

    cur_mtime = int(doc.get("mtime_ns") or 0)
    cur_size = int(doc.get("size_bytes") or 0)
    cached_mtime = int(doc.get("preview_mtime_ns") or 0)
    cached_size = int(doc.get("preview_size_bytes") or 0)

    meta_fresh = (
        cached_mtime == cur_mtime
        and cached_size == cur_size
        and bool(doc.get("preview_meta_json"))
        and doc.get("preview_meta_json") != "{}"
    )

    # Fast cache hit for custom cover
    if has_custom and meta_fresh:
        try:
            meta = json.loads(doc["preview_meta_json"])
            return custom_dest, meta
        except json.JSONDecodeError:
            pass

    # Fast cache hit for auto preview
    if (
        not has_custom
        and dest.is_file()
        and dest.stat().st_size > 0
        and meta_fresh
    ):
        try:
            meta = json.loads(doc["preview_meta_json"])
            if (doc.get("preview_source") or "auto") == "custom":
                conn.execute(
                    "UPDATE documents SET preview_source = 'auto', preview_focus = '50% 0%' WHERE id = ?",
                    (doc_id,),
                )
                doc["preview_source"] = "auto"
                doc["preview_focus"] = "50% 0%"
            return dest, meta
        except json.JSONDecodeError:
            pass

    source_root = config.source_dir.resolve()
    file_path = (source_root / doc["rel_path"]).resolve()
    if doc.get("is_missing") or not file_path.is_relative_to(source_root) or not file_path.is_file():
        meta = {
            "status": "missing",
            "status_label": "Tệp tạm thiếu trên đĩa",
            "sheet_count": 0,
            "sheet_name": "",
            "sheet_names": [],
        }
        return (custom_dest if has_custom else None), meta

    sample = extract_workbook_sample(file_path)
    meta = {
        "status": sample.get("status", "empty"),
        "status_label": sample.get("status_label", ""),
        "sheet_count": int(sample.get("sheet_count") or 0),
        "sheet_name": sample.get("sheet_name") or "",
        "sheet_names": sample.get("sheet_names") or [],
    }

    if has_custom:
        conn.execute(
            """
            UPDATE documents
            SET preview_meta_json = ?, preview_mtime_ns = ?, preview_size_bytes = ?
            WHERE id = ?
            """,
            (json.dumps(meta, ensure_ascii=False), cur_mtime, cur_size, doc_id),
        )
        doc["preview_meta_json"] = json.dumps(meta, ensure_ascii=False)
        doc["preview_mtime_ns"] = cur_mtime
        doc["preview_size_bytes"] = cur_size
        return custom_dest, meta

    render_workbook_preview_image(
        dest,
        title=doc["display_title"],
        folder_label=doc["collection_label"],
        filename=doc["filename"],
        sample=sample,
    )
    prev_ver = int(doc.get("preview_version") or 0)
    new_ver = prev_ver + 1
    conn.execute(
        """
        UPDATE documents
        SET preview_meta_json = ?, preview_mtime_ns = ?, preview_size_bytes = ?,
            preview_version = ?, preview_source = 'auto', preview_focus = '50% 0%'
        WHERE id = ?
        """,
        (json.dumps(meta, ensure_ascii=False), cur_mtime, cur_size, new_ver, doc_id),
    )
    doc["preview_meta_json"] = json.dumps(meta, ensure_ascii=False)
    doc["preview_mtime_ns"] = cur_mtime
    doc["preview_size_bytes"] = cur_size
    doc["preview_version"] = new_ver
    doc["preview_source"] = "auto"
    doc["preview_focus"] = "50% 0%"
    return dest, meta
