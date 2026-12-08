"""Regenerate the app icons in ytdlp_studio/assets/ (needs Pillow: pip install pillow).

The committed icons are already up to date; run this only after changing the design.
"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "ytdlp_studio" / "assets"
TOP, BOTTOM = (0x8B, 0x7D, 0xFF), (0x5A, 0x48, 0xE0)

# Geometry on a 256 x 256 canvas, shared by the PNG/ICO renderer and the SVG.
BOX = (16, 16, 240, 240, 56)            # x0, y0, x1, y1, corner radius
SHAFT = (110, 56, 146, 136)             # arrow shaft
HEAD = [(70, 124), (186, 124), (128, 186)]
TRAY = (66, 198, 190, 216, 9)


def render(size):
    s = 4 * size / 256  # draw 4x larger, then shrink for smooth edges
    big = int(256 * s)
    grad = Image.new("RGB", (big, big))
    px = grad.load()
    for y in range(big):
        for x in range(big):
            t = (x + y) / (2 * big)
            px[x, y] = tuple(int(a + (b - a) * t) for a, b in zip(TOP, BOTTOM, strict=True))
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle([v * s for v in BOX[:4]], radius=BOX[4] * s, fill=255)
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    d.rectangle([v * s for v in SHAFT], fill="white")
    d.polygon([(x * s, y * s) for x, y in HEAD], fill="white")
    d.rounded_rectangle([v * s for v in TRAY[:4]], radius=TRAY[4] * s, fill="white")
    return img.resize((size, size), Image.LANCZOS)


def svg():
    x0, y0, x1, y1, r = BOX
    tx0, ty0, tx1, ty1, tr = TRAY
    head = " ".join(f"{x},{y}" for x, y in HEAD)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#{TOP[0]:02x}{TOP[1]:02x}{TOP[2]:02x}"/>
      <stop offset="1" stop-color="#{BOTTOM[0]:02x}{BOTTOM[1]:02x}{BOTTOM[2]:02x}"/>
    </linearGradient>
  </defs>
  <rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" rx="{r}" fill="url(#g)"/>
  <rect x="{SHAFT[0]}" y="{SHAFT[1]}" width="{SHAFT[2] - SHAFT[0]}" height="{SHAFT[3] - SHAFT[1]}" fill="#fff"/>
  <polygon points="{head}" fill="#fff"/>
  <rect x="{tx0}" y="{ty0}" width="{tx1 - tx0}" height="{ty1 - ty0}" rx="{tr}" fill="#fff"/>
</svg>
"""


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    big = render(256)
    big.save(OUT / "icon-256.png")
    big.save(OUT / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    (OUT / "icon.svg").write_text(svg())
    print("wrote", ", ".join(p.name for p in sorted(OUT.iterdir())))


if __name__ == "__main__":
    main()
