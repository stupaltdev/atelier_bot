"""Healing stickers: little text badges (#MOOD, FOMO, YASS, LIT...) scattered over an image.

Two rules keep the scatter from looking like a disaster (issue #1):

- Safe zone: stickers keep clear of the healing eyes, and of each other.
- Margins: a sticker's whole rotated outline stays inside the image, away from the
  edges and out of the corners, so Discord's crop never turns YASS into ASS.

Everything is placed once, on one transparent layer the size of the image, so an
animated GIF gets the same stickers on every frame.
"""

import random
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_PATH = Path(__file__).parent / "healing-assets" / "fonts" / "DejaVuSans-Bold.ttf"

STICKER_TEXTS = [
    "#MOOD", "FOMO", "YASS", "LIT", "#HEALING", "SLAY", "IYKYK", "#BLESSED",
    "VIBES", "ICONIC", "NO CAP", "OMG", "BESTIE", "#SELFCARE", "PERIODT", "MAIN CHARACTER",
]

# (background, text) pairs, bright like the stickers on a phone's photo editor.
STICKER_COLORS = [
    ((228, 61, 172), (255, 255, 255)),  # atelier pink
    ((255, 214, 10), (20, 20, 20)),
    ((10, 132, 255), (255, 255, 255)),
    ((52, 199, 89), (255, 255, 255)),
    ((255, 149, 0), (255, 255, 255)),
    ((175, 82, 222), (255, 255, 255)),
    ((255, 59, 48), (255, 255, 255)),
    ((255, 255, 255), (20, 20, 20)),
]

LEVELS = ["small", "medium", "big"]

# Safe zone, as a fraction of the distance between the eyes: the gap kept around
# each face's eyes overlay.
EYES_GAP = {"small": 0.15, "medium": 0.5, "big": 1.0}
# Safe zone between stickers, as a fraction of the image's short side.
STICKER_GAP = {"small": 0.005, "medium": 0.02, "big": 0.045}
# Margin from the image edges, and the corner squares kept empty, as fractions of
# the image's short side.
EDGE_MARGIN = {"small": 0.02, "medium": 0.045, "big": 0.08}
CORNER_ZONE = {"small": 0.1, "medium": 0.16, "big": 0.24}

STICKER_HEIGHT = 0.085  # badge height, as a fraction of the image's short side
MIN_STICKER_HEIGHT = 18  # px; below this the text can't be read
MAX_ROTATION = 14  # degrees, either way
TRIES_PER_STICKER = 60


@dataclass(frozen=True)
class Box:
    left: float
    top: float
    right: float
    bottom: float

    def grow(self, by: float) -> "Box":
        return Box(self.left - by, self.top - by, self.right + by, self.bottom + by)

    def overlaps(self, other: "Box") -> bool:
        return (
            self.left < other.right
            and other.left < self.right
            and self.top < other.bottom
            and other.top < self.bottom
        )


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_PATH), size)


def render_badge(text: str, height: int, colors, angle: float) -> Image.Image:
    """One sticker: bold text on a rounded badge with a white rim and a soft shadow, rotated.

    The returned image is the full rotated outline (expand=True), so its size is the
    space the sticker really takes up.
    """
    bg, fg = colors
    font = _font(max(8, round(height * 0.56)))
    left, top, right, bottom = font.getbbox(text)
    text_w, text_h = right - left, bottom - top
    pad_x = round(height * 0.32)
    rim = max(2, round(height * 0.07))
    shadow = max(1, round(height * 0.06))
    width = text_w + 2 * pad_x

    # Room for the rim and shadow so nothing is clipped before rotation.
    border = rim + 2 * shadow
    canvas = Image.new("RGBA", (width + 2 * border, height + 2 * border), (0, 0, 0, 0))
    radius = round(height * 0.28)

    shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow_layer).rounded_rectangle(
        (border - rim, border - rim + shadow, border + width + rim, border + height + rim + shadow),
        radius + rim,
        fill=(0, 0, 0, 110),
    )
    canvas.alpha_composite(shadow_layer.filter(ImageFilter.GaussianBlur(shadow)))

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        (border - rim, border - rim, border + width + rim, border + height + rim),
        radius + rim,
        fill=(255, 255, 255, 255),
    )
    draw.rounded_rectangle((border, border, border + width, border + height), radius, fill=bg + (255,))
    draw.text(
        (border + pad_x - left, border + (height - text_h) / 2 - top), text, font=font, fill=fg + (255,)
    )

    rotated = canvas.rotate(angle, resample=Image.BICUBIC, expand=True)
    # Trim the transparent padding the rotation leaves, so the box is tight.
    return rotated.crop(rotated.getbbox())


def eyes_box(overlay_size: tuple[int, int], anchors: list[complex], left: complex, right: complex) -> Box:
    """Where the eyes overlay lands for one face, as an upright box in image pixels."""
    src_left, src_right = anchors
    # Same mapping as place_eyes(), forwards: image = (overlay - shift) / z.
    z = (src_right - src_left) / (right - left)
    shift = src_left - z * left
    w, h = overlay_size
    corners = [(complex(x, y) - shift) / z for x in (0, w) for y in (0, h)]
    return Box(
        min(c.real for c in corners),
        min(c.imag for c in corners),
        max(c.real for c in corners),
        max(c.imag for c in corners),
    )


def keep_out_zones(
    faces: list[tuple[complex, complex]],
    overlay_size: tuple[int, int],
    anchors: list[complex],
    safezone: str,
) -> list[Box]:
    zones = []
    for left, right in faces:
        gap = abs(right - left) * EYES_GAP[safezone]
        zones.append(eyes_box(overlay_size, anchors, left, right).grow(gap))
    return zones


def corner_zones(image_size: tuple[int, int], margins: str) -> list[Box]:
    w, h = image_size
    c = min(w, h) * CORNER_ZONE[margins]
    return [Box(0, 0, c, c), Box(w - c, 0, w, c), Box(0, h - c, c, h), Box(w - c, h - c, w, h)]


def sticker_count(image_size: tuple[int, int], rng: random.Random) -> int:
    """A handful, a few more on big wide images."""
    w, h = image_size
    extra = 1 if max(w, h) / min(w, h) > 1.6 else 0
    return rng.randint(3, 5) + extra


def build_layer(
    image_size: tuple[int, int],
    keep_out: list[Box],
    safezone: str = "medium",
    margins: str = "medium",
    rng: random.Random | None = None,
) -> tuple[Image.Image, int]:
    """A transparent layer the size of the image with stickers scattered on it.

    Returns the layer and how many stickers fit (0 if the image is too small or too
    crowded; the caller decides what to do then).
    """
    rng = rng or random.Random()
    w, h = image_size
    short = min(w, h)
    layer = Image.new("RGBA", image_size, (0, 0, 0, 0))
    height = round(short * STICKER_HEIGHT)
    if height < MIN_STICKER_HEIGHT:
        return layer, 0

    margin = short * EDGE_MARGIN[margins]
    gap = short * STICKER_GAP[safezone]
    blocked = list(keep_out) + corner_zones(image_size, margins)
    placed: list[Box] = []

    texts = rng.sample(STICKER_TEXTS, len(STICKER_TEXTS))
    colors = rng.sample(STICKER_COLORS, len(STICKER_COLORS))
    target = sticker_count(image_size, rng)

    for i, text in enumerate(texts):
        if len(placed) >= target:
            break
        # Each sticker a touch bigger or smaller than the next, like hand-placed ones.
        size = max(MIN_STICKER_HEIGHT, round(height * rng.uniform(0.85, 1.2)))
        badge = render_badge(text, size, colors[i % len(colors)], rng.uniform(-MAX_ROTATION, MAX_ROTATION))
        bw, bh = badge.size
        if bw > w - 2 * margin or bh > h - 2 * margin:
            continue  # too long for this image (e.g. MAIN CHARACTER on a narrow one)

        for _ in range(TRIES_PER_STICKER):
            x = rng.uniform(margin, w - margin - bw)
            y = rng.uniform(margin, h - margin - bh)
            box = Box(x, y, x + bw, y + bh)
            if any(box.overlaps(z) for z in blocked):
                continue
            if any(box.grow(gap).overlaps(p) for p in placed):
                continue
            layer.alpha_composite(badge, (round(x), round(y)))
            placed.append(box)
            break

    return layer, len(placed)
