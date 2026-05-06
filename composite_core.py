"""Pure compositing pipeline shared by the Tkinter GUI and the CLI script.

This module is intentionally Tk-free and side-effect-free: pass in PIL images
and a CompositeParams, get back a CompositeResult. Both gui.py and compose.py
delegate the scale-and-paste pipeline here. POLISH_PROMPT also lives here as
the single source of truth.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from PIL import Image, ImageFilter

__version__ = "1.0.0"

POLISH_PROMPT = (
    "This image is a composite. Preserve the watch exactly — do not change its "
    "size, position, dial, hands, or case. Only improve the blending: add a "
    "realistic soft shadow under the watch and strap, match the skin tone's "
    "lighting to the watch's highlights, and soften the edge where the strap "
    "meets the wrist. Do not regenerate the watch."
)


@dataclass
class CompositeParams:
    """All numeric inputs to a composite. Tk-free; callers translate their
    own widgets/CLI args into one of these.

    case_pts is None or a list of two (x, y) points in watch-PNG coordinates
    marking the case's widest horizontal extent. When absent, the pipeline
    falls back to scaling by full watch-PNG width (CLI-style).
    """
    case_mm: float
    wrist_mm: float
    watch_center: tuple[float, float]
    wrist_pts: list[tuple[float, float]]
    case_h_mm: float = 0.0  # 0 means "use case_mm" (square assumption)
    strap_above_mm: float = 20.0
    strap_below_mm: float = 20.0
    rotation: float = 0.0
    bend: float = 0.0
    shadow: bool = True
    case_pts: Optional[list[tuple[float, float]]] = None
    flip_h: bool = False           # mirror watch horizontally (left/right wrist swap)
    skew_x_deg: float = 0.0        # horizontal shear in degrees, applied after bend
    shadow_opacity: float = 0.45   # 0..1 multiplier on the shadow's alpha


@dataclass
class CompositeResult:
    image: Image.Image           # RGBA model with watch (and shadow) composited
    mask: Image.Image            # L-mode, model-sized, 255 where watch alpha > 128
    watch_layer: Image.Image     # transformed watch RGBA, post-scale/bend/rotate
    paste_xy: tuple[int, int]    # where watch_layer was pasted onto image


def wrist_px(wrist_pts: list[tuple[float, float]]) -> Optional[float]:
    if len(wrist_pts) != 2:
        return None
    (x1, y1), (x2, y2) = wrist_pts
    return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5


def case_px(case_pts: Optional[list[tuple[float, float]]]) -> Optional[float]:
    if not case_pts or len(case_pts) != 2:
        return None
    (x1, y1), (x2, y2) = case_pts
    return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5


def apply_bend(watch: Image.Image, case_top: float, case_bot: float, bend: float) -> Image.Image:
    """Per-row horizontal shift in strap regions to simulate wrist curvature.

    Shift grows quadratically with distance from the case edges. Case rows
    (between case_top and case_bot) are untouched. Output canvas is padded
    horizontally so shifted rows aren't clipped.

    Vectorized with numpy: builds a (H, out_W) column-index map and gathers
    pixels in one indexing pass, avoiding the per-row PIL allocation that
    dominated cost on tall watch images.
    """
    W, H = watch.size
    top_len = max(1.0, case_top)
    bot_len = max(1.0, H - case_bot)
    # Per-region cap: an asymmetric strap (e.g. 40 above / 10 below) used to
    # barely bend because max_shift was clamped to min(top_len, bot_len). Each
    # region now scales by its own length so the longer side bends fully.
    max_shift_top = (bend / 100.0) * top_len * 0.5
    max_shift_bot = (bend / 100.0) * bot_len * 0.5
    pad = int(max(abs(max_shift_top), abs(max_shift_bot))) + 2

    arr = np.asarray(watch)  # (H, W, 4) uint8

    y_idx = np.arange(H)
    above = y_idx < case_top
    below = y_idx > case_bot
    norm_above = (case_top - y_idx) / top_len
    norm_below = (y_idx - case_bot) / bot_len
    shifts = np.where(above, max_shift_top * norm_above ** 2,
             np.where(below, max_shift_bot * norm_below ** 2, 0.0))
    shifts = np.round(shifts).astype(np.int64)

    out_W = W + 2 * pad
    out_arr = np.zeros((H, out_W, 4), dtype=arr.dtype)
    # Per-row contiguous slice copy. Each row is uniformly shifted, so a 1D
    # destination slice + a 1D source slice is the bandwidth-optimal pattern;
    # 2D advanced indexing here is several× slower for the same effect.
    for y in range(H):
        s = pad + int(shifts[y])
        out_arr[y, s:s + W] = arr[y]

    return Image.fromarray(out_arr, mode="RGBA")


def apply_skew_x(img: Image.Image, skew_deg: float) -> Image.Image:
    """Horizontal shear: every row shifts by tan(skew_deg) * (y - H/2).

    Pads the canvas so no rows are clipped. Returns img unchanged when the
    angle is effectively zero. Pivot is the vertical center, so the case row
    (which sits roughly at H/2 after a centered crop) barely moves.
    """
    if abs(skew_deg) < 0.1:
        return img
    skew = math.tan(math.radians(skew_deg))
    W, H = img.size
    pad = int(math.ceil(abs(skew) * H / 2)) + 2
    new_W = W + 2 * pad
    # PIL AFFINE uses inverse mapping: src = (a*x + b*y + c, d*x + e*y + f).
    # Forward: dst_x = src_x + pad + skew * (y - H/2)
    # Inverse: src_x = dst_x - pad - skew * (y - H/2)
    matrix = (1, -skew, -pad + skew * H / 2,
              0, 1, 0)
    return img.transform((new_W, H), Image.AFFINE, matrix,
                         resample=Image.BICUBIC, fillcolor=(0, 0, 0, 0))


def compose(model: Image.Image, watch: Image.Image,
            params: CompositeParams) -> Optional[CompositeResult]:
    """Scale, transform, and composite the watch onto the model photo.

    Returns None if any essential input is missing or invalid (no watch_center,
    fewer than 2 wrist_pts, or non-positive case_mm/wrist_mm).
    """
    if model is None or watch is None:
        return None
    if params.watch_center is None or len(params.wrist_pts) != 2:
        return None
    if params.case_mm <= 0 or params.wrist_mm <= 0:
        return None

    case_h_mm = params.case_h_mm or params.case_mm
    strap_above_mm = max(0.0, params.strap_above_mm)
    strap_below_mm = max(0.0, params.strap_below_mm)

    wp = wrist_px(params.wrist_pts)
    if wp is None or wp <= 0:
        return None
    target_case_px = wp * (params.case_mm / params.wrist_mm)

    cp_png = case_px(params.case_pts)

    work = watch
    case_top_png: Optional[float] = None
    case_bot_png: Optional[float] = None
    if cp_png and params.case_pts and len(params.case_pts) == 2:
        mm_to_px = cp_png / params.case_mm
        case_center_y_png = (params.case_pts[0][1] + params.case_pts[1][1]) / 2
        case_h_px_png = case_h_mm * mm_to_px
        case_top_png = case_center_y_png - case_h_px_png / 2
        case_bot_png = case_center_y_png + case_h_px_png / 2

        crop_top = max(0, int(round(case_top_png - strap_above_mm * mm_to_px)))
        crop_bot = min(work.height, int(round(case_bot_png + strap_below_mm * mm_to_px)))
        if crop_bot - crop_top >= 4:
            work = work.crop((0, crop_top, work.width, crop_bot))
            case_top_png -= crop_top
            case_bot_png -= crop_top

    if cp_png:
        scale_factor = target_case_px / cp_png
    else:
        scale_factor = target_case_px / watch.width

    new_w = max(4, round(work.width * scale_factor))
    new_h = max(4, round(work.height * scale_factor))
    work = work.resize((new_w, new_h), Image.LANCZOS)

    if params.flip_h:
        work = work.transpose(Image.FLIP_LEFT_RIGHT)

    case_top_scaled = case_top_png * scale_factor if case_top_png is not None else None
    case_bot_scaled = case_bot_png * scale_factor if case_bot_png is not None else None

    if abs(params.bend) > 0.5 and case_top_scaled is not None and case_bot_scaled is not None:
        work = apply_bend(work, case_top_scaled, case_bot_scaled, params.bend)

    if abs(params.skew_x_deg) >= 0.1:
        work = apply_skew_x(work, params.skew_x_deg)

    if params.rotation:
        work = work.rotate(params.rotation, resample=Image.BICUBIC, expand=True)

    cx, cy = params.watch_center
    px = int(cx - work.width / 2)
    py = int(cy - work.height / 2)

    composite = model if model.mode == "RGBA" else model.convert("RGBA")
    composite = composite.copy()

    if params.shadow:
        op = max(0.0, min(1.0, params.shadow_opacity))
        alpha = work.split()[3].point(lambda a, op=op: int(a * op))
        sh = Image.new("RGBA", work.size, (0, 0, 0, 0))
        sh.putalpha(alpha)
        blur = max(6, work.width // 20)
        sh = sh.filter(ImageFilter.GaussianBlur(blur))
        composite.alpha_composite(sh, (px + 4, py + 8))
    composite.alpha_composite(work, (px, py))

    mask = Image.new("L", model.size, 0)
    mask_alpha = work.split()[3].point(lambda a: 255 if a > 128 else 0)
    mask.paste(mask_alpha, (px, py), mask_alpha)

    return CompositeResult(
        image=composite, mask=mask, watch_layer=work, paste_xy=(px, py))
