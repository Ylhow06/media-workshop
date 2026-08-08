"""Phase 5: Generate all miniprogram icon resources using Pillow."""
import math, os
from PIL import Image, ImageDraw

OUT_DIR = os.path.join(os.path.dirname(__file__), "miniprogram", "images")
os.makedirs(OUT_DIR, exist_ok=True)

GRAY = "#999999"
BLUE = "#1677FF"
WHITE = "#FFFFFF"
BG = "#F5F5F5"


def save(img: Image.Image, name: str):
    path = os.path.join(OUT_DIR, name)
    img.save(path, "PNG")
    print(f"  OK {name}")


def make_canvas(size: int, bg: str = WHITE) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGBA", (size, size), bg)
    return img, ImageDraw.Draw(img)


# ── helpers ──────────────────────────────────────────────
def draw_house(draw: ImageDraw.ImageDraw, size: int, color: str, filled: bool):
    """Simple house shape: roof triangle + body rectangle + door."""
    m = size // 16  # margin
    w = size - 2 * m
    roof_top = (size // 2, m + 2)
    roof_left = (m + 2, size // 3)
    roof_right = (size - m - 2, size // 3)
    body_top = size // 3
    body_bottom = size - m - 2
    body_left = m + size // 6
    body_right = size - m - size // 6

    if filled:
        draw.polygon([roof_top, roof_left, roof_right], fill=color)
        draw.rectangle([body_left, body_top, body_right, body_bottom], fill=color)
        # white door
        door_w = w // 5
        door_h = (body_bottom - body_top) // 2
        door_x1 = size // 2 - door_w // 2
        door_x2 = size // 2 + door_w // 2
        door_y2 = body_bottom
        door_y1 = body_bottom - door_h
        draw.rectangle([door_x1, door_y1, door_x2, door_y2], fill=WHITE)
    else:
        lw = max(3, size // 27)
        draw.polygon([roof_top, roof_left, roof_right], outline=color, width=lw)
        draw.rectangle([body_left, body_top, body_right, body_bottom], outline=color, width=lw)
        door_w = w // 5
        door_h = (body_bottom - body_top) // 2
        door_x1 = size // 2 - door_w // 2
        door_x2 = size // 2 + door_w // 2
        door_y2 = body_bottom
        door_y1 = body_bottom - door_h
        draw.rectangle([door_x1, door_y1, door_x2, door_y2], outline=color, width=lw)


def draw_clock(draw: ImageDraw.ImageDraw, size: int, color: str, filled: bool):
    """Simple clock face with hour/minute hands."""
    cx, cy = size // 2, size // 2
    r = size // 2 - size // 10
    lw = max(3, size // 27)

    if filled:
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
        # white hands
        hour_len = r * 0.45
        min_len = r * 0.65
        draw.line([cx, cy, cx, cy - int(hour_len)], fill=WHITE, width=lw + 2)
        draw.line([cx, cy, cx + int(min_len * 0.7), cy - int(min_len * 0.7)], fill=WHITE, width=lw)
        draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=WHITE)
    else:
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=lw)
        hour_len = r * 0.45
        min_len = r * 0.65
        draw.line([cx, cy, cx, cy - int(hour_len)], fill=color, width=lw)
        draw.line([cx, cy, cx + int(min_len * 0.7), cy - int(min_len * 0.7)], fill=color, width=lw)
        draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=color)


def draw_person(draw: ImageDraw.ImageDraw, size: int, color: str, filled: bool):
    """Simple person silhouette: circle head + semi-circle body."""
    cx, cy = size // 2, size // 2
    head_r = size // 6
    head_cy = size // 3
    body_top = head_cy + head_r
    body_bottom = size - size // 10
    body_half_w = size // 5
    lw = max(3, size // 27)

    if filled:
        draw.ellipse([cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r], fill=color)
        # body - trapezoid shape using arc
        draw.arc(
            [cx - body_half_w * 2, body_top - body_half_w, cx + body_half_w * 2, body_bottom],
            start=0, end=180, fill=color, width=body_half_w * 2)
        # fill the body
        draw.pieslice(
            [cx - body_half_w * 2, body_top - body_half_w, cx + body_half_w * 2, body_bottom],
            start=0, end=180, fill=color)
    else:
        draw.ellipse([cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r], outline=color, width=lw)
        draw.arc(
            [cx - body_half_w * 2, body_top - body_half_w, cx + body_half_w * 2, body_bottom],
            start=0, end=180, fill=color, width=lw)


def draw_upload(draw: ImageDraw.ImageDraw, size: int):
    """Upload icon: dashed box with upward arrow, decorative blue accent."""
    m = size // 8
    lw = max(3, size // 50)
    # rounded rect border
    r = size // 16
    draw.rounded_rectangle([m, m, size - m, size - m], radius=r, outline=BLUE, width=lw)
    # dashed effect — draw a second slightly smaller rect
    draw.rounded_rectangle(
        [m + lw * 2, m + lw * 2, size - m - lw * 2, size - m - lw * 2],
        radius=r - lw, outline=BLUE, width=1)
    # up arrow in center
    cx, cy = size // 2, size // 2
    arrow_h = size // 5
    arrow_w = size // 8
    # arrow shaft
    draw.line([cx, cy + arrow_h // 2, cx, cy - arrow_h // 2], fill=BLUE, width=lw + 2)
    # arrow head
    draw.polygon([
        cx - arrow_w, cy - arrow_h // 2 + arrow_w,
        cx, cy - arrow_h // 2 - arrow_w // 2,
        cx + arrow_w, cy - arrow_h // 2 + arrow_w,
    ], fill=BLUE)


def draw_default_avatar(draw: ImageDraw.ImageDraw, size: int):
    """Default avatar: light gray circle bg + white person silhouette."""
    cx, cy = size // 2, size // 2
    r = size // 2 - 2
    # background circle
    draw.ellipse([2, 2, size - 2, size - 2], fill="#E8E8E8")
    # person silhouette
    head_r = size // 5
    head_cy = size // 2 + 2
    body_top = head_cy + head_r
    body_half_w = size // 4

    draw.ellipse(
        [cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r],
        fill="#CCCCCC")
    draw.pieslice(
        [cx - body_half_w, body_top - head_r // 2, cx + body_half_w, size - 4],
        start=0, end=180, fill="#CCCCCC")


# ── Generate ─────────────────────────────────────────────
print("Generating icons...")

for name, color, filled in [
    ("tab-home.png", GRAY, False),
    ("tab-home-active.png", BLUE, True),
]:
    img, d = make_canvas(81)
    draw_house(d, 81, color, filled)
    save(img, name)

for name, color, filled in [
    ("tab-history.png", GRAY, False),
    ("tab-history-active.png", BLUE, True),
]:
    img, d = make_canvas(81)
    draw_clock(d, 81, color, filled)
    save(img, name)

for name, color, filled in [
    ("tab-mine.png", GRAY, False),
    ("tab-mine-active.png", BLUE, True),
]:
    img, d = make_canvas(81)
    draw_person(d, 81, color, filled)
    save(img, name)

# upload icon — larger decorative image
img, d = make_canvas(200, BG)
draw_upload(d, 200)
save(img, "upload.png")

# default avatar
img, d = make_canvas(200)
draw_default_avatar(d, 200)
save(img, "default-avatar.png")

print("Done — 8 icons generated.")
