from __future__ import annotations

import re
import unicodedata
from typing import Iterable

# Verified aliases grounded in `1 - note.txt` and `xào cúp pồ/Mayuki/1 - note.txt`
DEFAULT_ALIASES: list[tuple[str, list[str], str]] = [
    ("Maeda Atsuko", ["Maeda Atsuko", "Maeda", "Acchan", "mẻ Cà"], "1 - note.txt"),
    ("Oshima Yuko", ["Oshima Yuko", "Yuko", "Du Côn", "chú Yuu"], "1 - note.txt"),
    (
        "Takahashi Minami",
        ["Takahashi Minami", "Takamina", "anh Nam", "Tổng lùn", "Tổng quản"],
        "1 - note.txt",
    ),
    (
        "Watanabe Mayu",
        ["Watanabe Mayu", "Mayu", "Mayuyu", "cô Hiền", "Hiền đen", "mợ Dù", "mợ Du", "tiểu thiếu gia"],
        "1 - note.txt",
    ),
    (
        "Kojima Haruna",
        ["Kojima Haruna", "Kojima", "Kojima-san", "Kojiharu", "Nyannyan", "Nyan Nyan", "chủ tịch", "Nhàn", "Thị Nhàn"],
        "1 - note.txt",
    ),
    ("Kashiwagi Yuki", ["Kashiwagi Yuki", "Yukirin", "dì Tuyết", "dì Y", "mẹ Tiết"], "1 - note.txt"),
    ("Mayuki", ["Mayuki", "MaYuki", "MayuYukirin", "Mayukirin"], "xào cúp pồ/Mayuki/1 - note.txt"),
    ("KojiYuu", ["KojiYuu", "Kojiyuu"], "1 - note.txt"),
    ("AtsuMina", ["AtsuMina", "Atsumina"], "xào cúp pồ/1 - note.txt"),
    ("DoubleMatsui", ["DoubleMatsui", "wMatsui", "Matsui Rena", "Matsui Jurina", "Rena", "Jurina"], "xào cúp pồ/1 - note.txt"),
    ("Sashihara Rino", ["Sashihara Rino", "Sasshi", "Xị", "Xị Tuyết", "Xá Xị"], "xào cúp pồ/Mayuki/1 - note.txt"),
    ("Minegishi Minami", ["Minegishi Minami", "Miichan"], "Kho ghi chú"),
    ("TakaYuu", ["TakaYuu", "cặp đôi 3 mét"], "Kho ghi chú"),
    ("SayuMai", ["SayuMai", "Shiraishi Mai", "Matsumura Sayuri"], "xào cúp pồ/SayuMai"),
    ("Akimoto Sayaka", ["Akimoto Sayaka", "Sayaka"], "Kho ghi chú"),
    ("Miyazawa Sae", ["Miyazawa Sae", "Sae"], "Kho ghi chú"),
    ("Shinoda Mariko", ["Shinoda Mariko", "Mariko"], "Kho ghi chú"),
    ("Itano Tomomi", ["Itano Tomomi", "Tomochin", "Tôm Chiên"], "Kho ghi chú"),
]

COLLECTION_DISPLAY_MAP: dict[str, str] = {
    "": "Thư mục gốc",
    "akbingo": "AKBINGO!",
    "Anni": "Kỷ niệm",
    "Anni/AKB 10 anni": "Kỷ niệm 10 năm",
    "Anni/AKB 20 anni": "Kỷ niệm 20 năm",
    "Anni/Team B - 20 anni": "Team B · 20 năm",
    "Anni/Team K - 20 anni": "Team K · 20 năm",
    "bên lề": "Bên lề",
    "bên lề/concert": "Bên lề · Concert",
    "concert": "Concert",
    "m": "Tab nhạc (m)",
    "Majisuka Gakuen": "Majisuka Gakuen",
    "xào cúp pồ": "Xào cúp pồ",
    "xào cúp pồ/AtsuMina": "Xào cúp pồ · AtsuMina",
    "xào cúp pồ/DoubleMatsui": "Xào cúp pồ · DoubleMatsui",
    "xào cúp pồ/KojiYuu": "Xào cúp pồ · KojiYuu",
    "xào cúp pồ/Mayuki": "Xào cúp pồ · Mayuki",
    "xào cúp pồ/Mayuki/sinh nhật": "Mayuki · Sinh nhật",
    "xào cúp pồ/SayuMai": "Xào cúp pồ · SayuMai",
}


def normalize_vn(text: str | None) -> str:
    """Normalize Vietnamese text for accent-insensitive search, explicitly folding đ/Đ -> d."""
    if not text:
        return ""
    s = unicodedata.normalize("NFC", str(text))
    s = s.replace("đ", "d").replace("Đ", "d")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.casefold()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def normalize_match_stem(stem: str) -> str:
    """Normalize filename stem for case-insensitive Unicode TXT pairing within a directory."""
    return unicodedata.normalize("NFC", stem).casefold().strip()


def slugify(text: str) -> str:
    base = normalize_vn(text)
    slug = re.sub(r"\s+", "-", base).strip("-")
    return slug[:72] or "bai-viet"


def collection_label_for(dir_rel: str) -> str:
    norm_dir = dir_rel.replace("\\", "/").strip("/")
    if not norm_dir:
        return "Góc tổng hợp"
    if norm_dir in COLLECTION_DISPLAY_MAP:
        return COLLECTION_DISPLAY_MAP[norm_dir]
    parts = [p.strip() for p in norm_dir.split("/") if p.strip()]
    return " · ".join(parts)


def folder_context_label_for(dir_rel: str) -> str:
    """Clear folder context label for documents (distinguishing root vs bên lề vs m)."""
    norm_dir = dir_rel.replace("\\", "/").strip("/")
    if not norm_dir:
        return "Thư mục gốc"
    return COLLECTION_DISPLAY_MAP.get(norm_dir, norm_dir)


def collection_group_for(dir_rel: str) -> str:
    """Top-level folder group key for compact library filtering."""
    norm_dir = dir_rel.replace("\\", "/").strip("/")
    if not norm_dir:
        return "root"
    return norm_dir.split("/")[0]


def clean_display_title(stem: str) -> tuple[str, str]:
    """Produce a readable title from a filename stem; return (display_title, source_caption)."""
    raw = unicodedata.normalize("NFC", stem).strip()
    cleaned = re.sub(r"\s*…\s*Xem thêm\s*$", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*Ẩn bớt\s*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -_")
    if not cleaned:
        cleaned = raw

    source_caption = ""
    display = cleaned
    if len(cleaned) > 78:
        source_caption = raw
        cut = cleaned[:75]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        display = cut.rstrip(" ,;:-") + "…"
    elif raw != cleaned:
        source_caption = raw
    return display, source_caption


def format_size(size_bytes: int) -> str:
    if size_bytes >= 1024**3:
        return f"{size_bytes / (1024**3):.2f} GB"
    if size_bytes >= 1024**2:
        return f"{size_bytes / (1024**2):.1f} MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.0f} KB"
    return f"{size_bytes} B"


def parse_saved_blocks(raw_text: str) -> list[dict[str, str]]:
    """
    Parse raw TXT into display blocks WITHOUT altering verbatim content or guessing authorship.
    Supports visual rendering of `*` paragraphs, `->` reply lines, and `---` separators.
    """
    if not raw_text or not raw_text.strip():
        return []

    blocks: list[dict[str, str]] = []
    current_lines: list[str] = []

    def flush(kind: str = "paragraph") -> None:
        if current_lines:
            text = "\n".join(current_lines).strip()
            if text:
                blocks.append({"kind": kind, "text": text})
            current_lines.clear()

    for line in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if re.fullmatch(r"-{3,}", stripped):
            flush()
            blocks.append({"kind": "divider", "text": stripped})
        elif stripped == "*":
            flush()
            blocks.append({"kind": "marker", "text": "*"})
        elif stripped.startswith("->"):
            flush()
            blocks.append({"kind": "reply", "text": stripped})
        elif stripped == "":
            flush()
        else:
            current_lines.append(line.rstrip())
    flush()
    return blocks


def split_tags(tags_text: str | None) -> list[str]:
    if not tags_text:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for raw in re.split(r"[,;\n]+", tags_text):
        tag = raw.strip()
        if not tag:
            continue
        key = normalize_vn(tag)
        if key and key not in seen:
            seen.add(key)
            result.append(tag)
    return result


def build_search_blob(parts: Iterable[str | None]) -> str:
    joined = " ".join(p for p in parts if p)
    return normalize_vn(joined)
