"""Generate crisp CRM-aligned neXt Ghostwriter icon assets (PNG & multi-size ICO)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path(__file__).resolve().parent / "assets"


def _make_icon(size: int = 512) -> Image.Image:
    # Base transparent canvas
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer Navy rounded square (#1b2538)
    r_outer = int(size * 0.22)
    draw.rounded_rectangle([0, 0, size - 1, size - 1], radius=r_outer, fill=(27, 37, 56, 255))

    # Inner orange-to-red gradient tile (#f97316 -> #dc2626)
    pad = int(size * 0.11)
    inner_w = size - 2 * pad
    r_inner = int(size * 0.17)

    grad = Image.new("RGBA", (inner_w, inner_w), (0, 0, 0, 0))
    gpx = grad.load()
    for y in range(inner_w):
        for x in range(inner_w):
            t = (x + y) / max(1, (2 * inner_w - 2))
            r = int(249 * (1 - t) + 220 * t)
            g = int(115 * (1 - t) + 38 * t)
            b = int(22 * (1 - t) + 38 * t)
            gpx[x, y] = (r, g, b, 255)

    mask = Image.new("L", (inner_w, inner_w), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, inner_w - 1, inner_w - 1], radius=r_inner, fill=255)
    img.paste(grad, (pad, pad), mask)

    # Bold "nG" monogram
    font = None
    for cand in (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
        if Path(cand).exists():
            font = ImageFont.truetype(cand, int(size * 0.37))
            break
    if font is None:
        font = ImageFont.load_default()

    text = "nG"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (size - tw) / 2 - bbox[0]
    ty = (size - th) / 2 - bbox[1] - size * 0.02
    draw.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))
    return img


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    master = _make_icon(512)
    png_path = OUT_DIR / "app_icon.png"
    ico_path = OUT_DIR / "app_icon.ico"
    master.save(str(png_path), format="PNG")
    master.save(
        str(ico_path),
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"Generated {png_path} and {ico_path}")


if __name__ == "__main__":
    main()
