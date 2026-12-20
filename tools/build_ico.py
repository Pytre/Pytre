"""Builds the Windows icon (.ico) of a PNG image of the app, e.g. a new seasonal image:

    python tools/build_ico.py Pytre_Core/res/images/app_christmas.png [more images...]

writes Pytre_Core/res/images/app_christmas.ico next to it. Every size Windows shows an icon at is in the file, so it
never downscales an image itself (its downscaling blurs the title bar icon): 16, 20, 24 and 32 px for the title bar
at 100 % to 200 % display scaling, 40, 48 and 64 px for the taskbar and Explorer, 256 px for the large views.
Each size is downscaled by ImageMagick with its default filter (Mitchell), with alpha. As Windows expects it, the
sizes up to 64 px are 32-bit BMP images and only the 256 px one is a PNG: Tk reads the BMP images of an .ico, not
the PNG ones.

Requires ImageMagick 7 (the `magick` command) in the PATH. The source should be the 512 px image."""

import argparse
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)
PNG_MIN_SIZE = 256  # the sizes from it are stored as PNG, the smaller ones as BMP


def _pixels(source: Path, size: int) -> bytes:
    """RGBA pixels of `source` downscaled to `size` x `size`, rows from the top"""
    result = subprocess.run(
        ["magick", str(source), "-resize", f"{size}x{size}!", "-depth", "8", "RGBA:-"], check=True, capture_output=True
    )
    return result.stdout


def _bmp_image(rgba: bytes, size: int) -> bytes:
    """Image of an icon in BMP format: header of twice the height (the image then its mask), 32-bit BGRA pixels rows
    from the bottom, then the 1-bit mask of the transparent pixels, each row padded to 4 bytes"""
    rows = [rgba[y * size * 4 : (y + 1) * size * 4] for y in range(size)][::-1]  # from the bottom
    pixels = b"".join(bytes(row[i + c] for i in range(0, len(row), 4) for c in (2, 1, 0, 3)) for row in rows)

    mask_row_bytes = (size + 31) // 32 * 4
    mask = b""
    for row in rows:
        bits = bytearray(mask_row_bytes)
        for x in range(size):
            if row[x * 4 + 3] == 0:  # fully transparent
                bits[x // 8] |= 0x80 >> (x % 8)
        mask += bytes(bits)

    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(pixels) + len(mask), 0, 0, 0, 0)
    return header + pixels + mask


def _png_image(source: Path, size: int, work: Path) -> bytes:
    png = work / f"{size}.png"
    subprocess.run(["magick", str(source), "-resize", f"{size}x{size}!", f"png32:{png}"], check=True)
    return png.read_bytes()


def build_ico(source: Path, target: Path, sizes: tuple[int, ...] = ICO_SIZES) -> None:
    """Writes `target`, an icon holding `source` downscaled to each of `sizes`, smallest first.
    Raises subprocess.CalledProcessError if ImageMagick fails."""
    with tempfile.TemporaryDirectory() as work:
        images: list[tuple[int, bytes]] = []
        for size in sizes:
            if size >= PNG_MIN_SIZE:
                images.append((size, _png_image(source, size, Path(work))))
            else:
                images.append((size, _bmp_image(_pixels(source, size), size)))

    header = struct.pack("<HHH", 0, 1, len(images))  # reserved, type 1 = icon, number of images
    offset = len(header) + 16 * len(images)  # the images follow the directory, one 16-byte entry per image
    directory, data = b"", b""
    for size, png in images:
        dimension = 0 if size >= 256 else size  # one byte: 0 stands for 256
        directory += struct.pack("<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(png), offset + len(data))
        data += png

    target.write_bytes(header + directory + data)


def main() -> int:
    parser = argparse.ArgumentParser(description="Builds the .ico of PNG images of the app, next to each of them.")
    parser.add_argument("sources", nargs="+", type=Path, help="PNG images, ideally 512 px")
    args = parser.parse_args()

    if shutil.which("magick") is None:
        print("ImageMagick 7 (the magick command) isn't in the PATH", file=sys.stderr)
        return 1

    for source in args.sources:
        if source.suffix.lower() != ".png" or not source.is_file():
            print(f"Not a PNG file: {source}", file=sys.stderr)
            return 1

        target = source.with_suffix(".ico")
        build_ico(source, target)
        print(f"{target} ({target.stat().st_size} bytes, {len(ICO_SIZES)} sizes)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
