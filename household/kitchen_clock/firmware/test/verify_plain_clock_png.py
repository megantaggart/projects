"""Validate actual runtime C++ PNG output with installed WSL g++ and Pillow.

Run using the firmware virtual environment's Python. No toolchain is downloaded;
generated files go into the ignored .esphome directory by default.
"""

from __future__ import annotations

import argparse
from io import BytesIO
from pathlib import Path
import struct
import subprocess
import zlib

from PIL import Image, ImageDraw


FIRMWARE = Path(__file__).resolve().parents[1]
CASES = (
    ("friday", "12:34 | FRI / NOV 27"),
    ("year_before", "23:59 | THU / DEC 31 (2026)"),
    ("year_after", "00:00 | FRI / JAN 01 (2027)"),
    ("month_before", "23:59 | SAT / OCT 31"),
    ("month_after", "00:00 | SUN / NOV 01"),
    *((name, f"12:34 | {name.upper()} / NOV {day}")
      for name, day in zip(("sun", "mon", "tue", "wed", "thu", "fri", "sat"), range(22, 29))),
)
SIGNATURE = b"\x89PNG\r\n\x1a\n"


def wsl_path(path: Path) -> str:
    path = path.resolve()
    if len(path.drive) != 2 or path.drive[1] != ":":
        raise ValueError("The WSL validator expects a Windows drive path")
    return f"/mnt/{path.drive[0].lower()}{path.as_posix()[2:]}"


def validate_png(data: bytes) -> Image.Image:
    assert 0 < len(data) < 12 * 1024, f"PNG exceeds a single transfer window: {len(data)}"
    assert data.startswith(SIGNATURE), "Invalid PNG signature"
    chunks: list[tuple[bytes, bytes]] = []
    position = len(SIGNATURE)
    while position < len(data):
        assert position + 12 <= len(data), "Truncated chunk"
        size = struct.unpack_from(">I", data, position)[0]
        kind = data[position + 4:position + 8]
        end = position + 8 + size
        assert end + 4 <= len(data), "Truncated chunk data"
        payload = data[position + 8:end]
        expected_crc = struct.unpack_from(">I", data, end)[0]
        assert zlib.crc32(kind + payload) & 0xFFFFFFFF == expected_crc, f"Invalid {kind!r} CRC"
        chunks.append((kind, payload))
        position = end + 4

    assert chunks[0][0] == b"IHDR" and chunks[-1] == (b"IEND", b"")
    assert struct.unpack(">IIBBBBB", chunks[0][1]) == (96, 16, 8, 2, 0, 0, 0), "Expected RGB8 PNG"
    assert b"PLTE" not in [kind for kind, _ in chunks], "Expected truecolour, not palette PNG"
    compressed = b"".join(payload for kind, payload in chunks if kind == b"IDAT")
    assert len(compressed) >= 3 and compressed[2] & 7 == 3, (
        "Expected one final fixed-Huffman DEFLATE block, not a stored block"
    )
    raw = zlib.decompress(compressed)  # Also checks the zlib Adler-32 checksum.
    assert len(raw) == 16 * (1 + 96 * 3)
    assert len(compressed) < len(raw), "PNG does not compress its RGB scanlines"

    with Image.open(BytesIO(data)) as encoded:
        encoded.verify()
    with Image.open(BytesIO(data)) as encoded:
        assert encoded.size == (96, 16)
        assert encoded.mode == "RGB"
        image = encoded.convert("RGB")
    colours = image.getcolors(maxcolors=2)
    assert colours is not None and {colour for _, colour in colours} == {
        (0, 0, 0), (255, 255, 255)
    }, "Non-monochrome pixels"
    assert all(image.getpixel((x, y)) == (0, 0, 0)
               for x in range(96) for y in (0, 15)), "Lit top/bottom edge"
    assert all(image.getpixel((x, y)) == (0, 0, 0)
               for x in (0, 95) for y in range(16)), "Lit left/right edge"
    return image


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default="/usr/bin/g++")
    parser.add_argument("--wsl-distro", default="Ubuntu-24.04")
    parser.add_argument("--output", type=Path, default=FIRMWARE / ".esphome/plain-clock-png-test")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    executable = args.output / "plain_clock_png_samples"
    wsl = ["wsl.exe", "-d", args.wsl_distro, "--"]
    subprocess.run(wsl + [
        args.compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
        wsl_path(Path(__file__).with_name("plain_clock_png_samples.cpp")),
        "-o", wsl_path(executable),
    ], check=True)
    subprocess.run(wsl + [wsl_path(executable), wsl_path(args.output)], check=True)

    sheet = Image.new("RGB", (788, 5 * 160), (35, 35, 35))
    draw = ImageDraw.Draw(sheet)
    weekdays = Image.new("RGB", (500, 7 * 112), (35, 35, 35))
    weekday_draw = ImageDraw.Draw(weekdays)
    samples = {}
    images = {}
    for index, (name, label) in enumerate(CASES):
        png_path = args.output / f"clock_{name}.png"
        data = png_path.read_bytes()
        image = validate_png(data)
        samples[name] = data
        images[name] = image
        assert image.crop((60, 0, 64, 16)).getbbox() is None, "Time/date gutter must be clear"
        if index < 5:
            draw.text((10, index * 160 + 5), f"Actual C++ PNG: {label}", fill="white")
            sheet.paste(image.resize((768, 128), Image.Resampling.NEAREST), (10, index * 160 + 24))
        else:
            row = index - 5
            weekday_draw.text((10, row * 112 + 3), label, fill="white")
            weekdays.paste(image.resize((480, 80), Image.Resampling.NEAREST), (10, row * 112 + 24))
        print(f"PASS {label}: {len(data)}-byte RGB8 fixed-Huffman PNG; CRCs/Adler-32 valid; black/white; empty edges")
    names = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
    assert len({images[name].crop((64, 0, 96, 8)).tobytes() for name in names}) == 7
    assert len({images[name].crop((0, 0, 60, 16)).tobytes() for name in names}) == 1
    assert images["friday"].crop((64, 0, 96, 8)).tobytes() == images["year_after"].crop((64, 0, 96, 8)).tobytes()
    assert samples["friday"] == samples["fri"]
    preview = args.output / "clock-samples-preview.png"
    sheet.save(preview)
    print(f"Visual review: {preview}")
    weekday_preview = args.output / "weekday-samples-preview.png"
    weekdays.save(weekday_preview)
    print(f"Weekday review: {weekday_preview}")


if __name__ == "__main__":
    main()
