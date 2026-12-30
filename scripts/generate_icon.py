"""Generate sleek multi-size radar icon at assets/ai_pulse.ico using Pillow."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = PROJECT_ROOT / "assets" / "ai_pulse.ico"
MASTER_LOGO_PNG = PROJECT_ROOT / "assets" / "ai_pulse_logo.png"
ICON_SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]


def render_radar_icon(canvas_size: int = 512) -> Image.Image:
    """Render a crisp, super-sampled radar-pulse emblem on an RGBA canvas."""
    s = canvas_size
    cx, cy = s / 2.0, s / 2.0

    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")

    # Rounded dark-slate background card
    pad = int(s * 0.04)
    radius = int(s * 0.22)
    draw.rounded_rectangle(
        (pad, pad, s - pad, s - pad),
        radius=radius,
        fill=(11, 17, 32, 255),
        outline=(30, 41, 59, 255),
        width=max(2, int(s * 0.014)),
    )

    # Subtle ambient radial glow in center
    glow_steps = 18
    max_glow_r = s * 0.40
    for i in range(glow_steps, 0, -1):
        frac = i / glow_steps
        r = max_glow_r * frac
        alpha = int(28 * (1.0 - frac) ** 1.6)
        draw.ellipse(
            (cx - r, cy - r, cx + r, cy + r),
            fill=(56, 189, 248, alpha),
        )

    # Radar sweep sector (layered translucent cyan pie wedges for smooth trail)
    sweep_r = s * 0.37
    sweep_box = (cx - sweep_r, cy - sweep_r, cx + sweep_r, cy + sweep_r)
    for step in range(14):
        start_deg = -75 + step * 3.5
        end_deg = start_deg + 4.5
        alpha = int(8 + step * 7.5)
        draw.pieslice(sweep_box, start=start_deg, end=end_deg, fill=(56, 189, 248, alpha))

    # Subtle crosshair axis lines
    axis_r = s * 0.37
    axis_w = max(1, int(s * 0.008))
    draw.line((cx - axis_r, cy, cx + axis_r, cy), fill=(56, 189, 248, 55), width=axis_w)
    draw.line((cx, cy - axis_r, cx, cy + axis_r), fill=(56, 189, 248, 55), width=axis_w)

    # Outer cyan radar ring
    r_outer = s * 0.37
    draw.ellipse(
        (cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer),
        outline=(56, 189, 248, 230),
        width=max(2, int(s * 0.026)),
    )

    # Middle warm-amber dual-track ring (Track A cyan + Track B amber motif)
    r_mid = s * 0.24
    draw.ellipse(
        (cx - r_mid, cy - r_mid, cx + r_mid, cy + r_mid),
        outline=(251, 191, 36, 225),
        width=max(2, int(s * 0.020)),
    )

    # Inner soft cyan ring
    r_inner = s * 0.13
    draw.ellipse(
        (cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner),
        outline=(56, 189, 248, 120),
        width=max(1, int(s * 0.012)),
    )

    # Leading radar beam line at -26 deg
    beam_rad = math.radians(-26.0)
    bx = cx + r_outer * math.cos(beam_rad)
    by = cy + r_outer * math.sin(beam_rad)
    draw.line((cx, cy, bx, by), fill=(125, 211, 252, 240), width=max(2, int(s * 0.018)))

    # Detected signal blips (amber creative spark + cyan algo spark)
    blips = [
        (-42.0, 0.29, (251, 191, 36, 255), 0.036),
        (145.0, 0.24, (56, 189, 248, 235), 0.026),
        (48.0, 0.31, (167, 139, 250, 225), 0.024),
    ]
    for angle_deg, dist_frac, color, dot_frac in blips:
        rad = math.radians(angle_deg)
        px = cx + (s * dist_frac) * math.cos(rad)
        py = cy + (s * dist_frac) * math.sin(rad)
        dr = s * dot_frac
        # Halo
        draw.ellipse((px - dr * 1.7, py - dr * 1.7, px + dr * 1.7, py + dr * 1.7), fill=(color[0], color[1], color[2], 70))
        # Core dot
        draw.ellipse((px - dr, py - dr, px + dr, py + dr), fill=color)

    # Luminous center pulse core
    r_core_halo = s * 0.095
    draw.ellipse(
        (cx - r_core_halo, cy - r_core_halo, cx + r_core_halo, cy + r_core_halo),
        fill=(56, 189, 248, 95),
    )
    r_core = s * 0.062
    draw.ellipse(
        (cx - r_core, cy - r_core, cx + r_core, cy + r_core),
        fill=(56, 189, 248, 255),
    )
    r_core_bright = s * 0.030
    draw.ellipse(
        (cx - r_core_bright, cy - r_core_bright, cx + r_core_bright, cy + r_core_bright),
        fill=(224, 242, 254, 255),
    )

    return img


def generate_icon(output_path: Path = DEFAULT_OUTPUT, master_png: Path = MASTER_LOGO_PNG) -> Path:
    """Generate and save multi-size .ico file, preferring the curated master logo PNG if present."""
    from PIL import ImageFilter

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if master_png.exists():
        master = Image.open(master_png).convert("RGBA")
    else:
        master = render_radar_icon(512)

    frames: list[Image.Image] = []
    for sz in ICON_SIZES:
        im = master.resize(sz, Image.Resampling.LANCZOS)
        if sz[0] <= 48:
            r, g, b, a = im.split()
            rgb = Image.merge("RGB", (r, g, b)).filter(
                ImageFilter.UnsharpMask(radius=0.8, percent=95, threshold=2)
            )
            r2, g2, b2 = rgb.split()
            im = Image.merge("RGBA", (r2, g2, b2, a))
        frames.append(im)

    frames[0].save(
        str(output_path),
        format="ICO",
        append_images=frames[1:],
        sizes=ICON_SIZES,
    )
    return output_path


if __name__ == "__main__":
    out = generate_icon()
    print(f"[OK] Generated multi-size icon: {out}")
