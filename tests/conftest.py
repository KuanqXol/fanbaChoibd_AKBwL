from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import AppConfig
from app.db import init_db
from app.main import create_app


def _make_tiny_jpeg() -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", (64, 48), color=(155, 59, 82))
    im.save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture()
def synthetic_vault(tmp_path: Path) -> Path:
    """Create a synthetic AKB vault mirroring all real edge cases without touching real Drive."""
    vault = tmp_path / "vault"
    vault.mkdir()

    # Ignored system/temp files
    (vault / "desktop.ini").write_text("[.ShellClassInfo]", encoding="utf-8")
    (vault / "~$AKBINGO.xlsx").write_bytes(b"lock")
    (vault / "AKBINGO!.xlsx").write_bytes(b"excel-placeholder")

    # Root 1 - note.txt
    (vault / "1 - note.txt").write_text(
        "Maeda Atsuko - Acchan - mẻ Cà\nOshima Yuko - Du Côn\nTakahashi Minami - Takamina - anh Nam\n",
        encoding="utf-8",
    )

    # Normal MP4 + TXT
    (vault / "Mayuyu và Ditto.mp4").write_bytes(b"0000ftypmp42" + b"A" * 4096)
    (vault / "Mayuyu và Ditto.txt").write_text(
        "Độ tương thích giữa Ditto và Watanabe Mayu\n*\nBình luận gốc\n-> Trả lời 1\n---\nGhi chú riêng",
        encoding="utf-8",
    )

    # Vietnamese đ/Đ clip
    (vault / "Đại hội thể thao 2015.mp4").write_bytes(b"0000ftypmp42" + b"B" * 2048)

    # Short post clip + TXT (anh Nam + Du Côn)
    (vault / "TakaYuu - cặp đôi 3 mét.mp4").write_bytes(b"0000ftypmp42" + b"C" * 2048)
    (vault / "TakaYuu - cặp đôi 3 mét.txt").write_text(
        "anh Nam cao 148cm\nDu Côn thì 152cm\n2 người cộng lại đúng tròn 3m :))",
        encoding="utf-8",
    )

    # JFIF image (must serve as image/jpeg)
    (vault / "người đàn bà dối gian.jfif").write_bytes(_make_tiny_jpeg())

    # Case-mismatch TXT in akbingo/
    akb_dir = vault / "akbingo"
    akb_dir.mkdir()
    (akb_dir / "Dokkiri hỏng đàn.mp4").write_bytes(b"0000ftypmp42" + b"D" * 2048)
    (akb_dir / "dokkiri hỏng đàn.txt").write_text("sau dokkiri này quý Tổng lùn zữ luôn", encoding="utf-8")

    # SayuMai manual TXT link case
    sayu_dir = vault / "xào cúp pồ" / "SayuMai"
    sayu_dir.mkdir(parents=True)
    (sayu_dir / "OPV Sự Thật Là Thật - SayuMai.mp4").write_bytes(b"0000ftypmp42" + b"E" * 2048)
    (sayu_dir / "New Text Document.txt").write_text("OPV Sự Thật Là Thật - SayuMai ghi chú ghép tay.", encoding="utf-8")

    # Birthday cluster: 4 videos + 1 image + paired TXTs
    bday_dir = vault / "xào cúp pồ" / "Mayuki" / "sinh nhật"
    bday_dir.mkdir(parents=True)
    for i in range(1, 5):
        (bday_dir / f"Mayuyu - 2026 - {i}.mp4").write_bytes(b"0000ftypmp42" + bytes([65 + i]) * 1024)
        (bday_dir / f"Mayuyu - 2026 - {i}.txt").write_text(f"Ghi chú sinh nhật phần {i}", encoding="utf-8")
    (bday_dir / "Choibd.jpg").write_bytes(_make_tiny_jpeg())
    (bday_dir / "Choibd.txt").write_text("Thương mãi chồng bibot của em", encoding="utf-8")

    # Oversized file (> max_file_bytes in test config, e.g. 20 KB threshold in test)
    concert_dir = vault / "concert"
    concert_dir.mkdir()
    (concert_dir / "Huge Saitama Disc 7.mkv").write_bytes(b"X" * 50_000)

    return vault


@pytest.fixture()
def app_config(synthetic_vault: Path, tmp_path: Path) -> AppConfig:
    data_dir = tmp_path / "app_data"
    cfg = AppConfig(
        source_dir=synthetic_vault,
        data_dir=data_dir,
        max_file_bytes=30_000,  # 30 KB threshold so Huge Saitama (50 KB) triggers oversized filter cleanly
    )
    cfg.ensure_data_dirs()
    init_db(cfg.db_path)
    return cfg


@pytest.fixture()
def client(app_config: AppConfig) -> TestClient:
    app = create_app(config=app_config, auto_init_scan=False)
    with TestClient(app) as tc:
        yield tc
