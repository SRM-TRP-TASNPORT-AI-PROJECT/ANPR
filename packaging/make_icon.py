"""Generate packaging/anpr.ico (multi-size) with Pillow. Run before PyInstaller."""
from pathlib import Path

from PIL import Image, ImageDraw


def draw(size: int) -> Image.Image:
    s = size / 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2 * s, 14 * s, 62 * s, 50 * s), radius=7 * s, fill=(247, 247, 242, 255), outline=(18, 22, 26, 255), width=max(1, round(3 * s)))
    d.rounded_rectangle((4 * s, 16 * s, 17 * s, 48 * s), radius=4 * s, fill=(27, 77, 161, 255))
    for x in (24, 34, 44):
        d.rectangle((x * s, 26 * s, (x + 6) * s, 38 * s), fill=(18, 22, 26, 255))
    return img


if __name__ == "__main__":
    out = Path(__file__).with_name("anpr.ico")
    draw(256).save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", out)
