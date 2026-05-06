"""Tests for the pure compositing pipeline.

Run: py -m unittest discover -s tests
(or: pytest tests/  if pytest is installed)
"""
import os
import sys
import unittest

# Allow running from the repo root or from inside tests/
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from PIL import Image  # noqa: E402

from composite_core import (  # noqa: E402
    CompositeParams,
    apply_bend,
    apply_skew_x,
    case_px,
    compose,
    wrist_px,
)


def make_watch(w=200, h=300, case_top=80, case_bot=180):
    """Synthetic watch RGBA: opaque rectangle from case_top to case_bot
    spanning full width (the 'case'); semi-transparent stripes above/below
    (the 'strap'). Just enough structure to verify cropping/scaling."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    pixels = img.load()
    for y in range(h):
        for x in range(w):
            if case_top <= y <= case_bot:
                pixels[x, y] = (200, 200, 200, 255)  # case: opaque
            elif case_top - 40 <= y < case_top or case_bot < y <= case_bot + 40:
                pixels[x, y] = (100, 50, 30, 255)    # strap: opaque
    return img


def make_model(w=800, h=1200):
    return Image.new("RGBA", (w, h), (220, 200, 180, 255))


def base_params(**overrides):
    p = CompositeParams(
        case_mm=40.0,
        wrist_mm=60.0,
        watch_center=(400.0, 600.0),
        wrist_pts=[(280.0, 600.0), (520.0, 600.0)],  # wrist_px = 240
        case_h_mm=40.0,
        strap_above_mm=20.0,
        strap_below_mm=20.0,
        rotation=0.0,
        bend=0.0,
        shadow=False,
        case_pts=[(10.0, 130.0), (190.0, 130.0)],     # case_px = 180
    )
    for k, v in overrides.items():
        setattr(p, k, v)
    return p


class ScaleFormulaTests(unittest.TestCase):
    """target_case_px = wrist_px * (case_mm / wrist_mm)."""

    def test_wrist_px_distance(self):
        self.assertEqual(wrist_px([(0, 0), (240, 0)]), 240.0)
        self.assertAlmostEqual(wrist_px([(0, 0), (3, 4)]), 5.0)

    def test_wrist_px_returns_none_when_not_two_points(self):
        self.assertIsNone(wrist_px([]))
        self.assertIsNone(wrist_px([(0, 0)]))

    def test_case_px_returns_none_when_unset(self):
        self.assertIsNone(case_px(None))
        self.assertIsNone(case_px([]))

    def test_target_width_matches_formula(self):
        # 240px wrist, 40mm case, 60mm wrist → 160px target case
        # case_pts span 180px in PNG → scale_factor 160/180
        # watch is 200px wide → resized width = round(200 * 160/180) = 178
        params = base_params()
        result = compose(make_model(), make_watch(), params)
        self.assertIsNotNone(result)
        # The cropped+scaled watch should have its case spanning 160px
        self.assertEqual(result.watch_layer.width, 178)

    def test_full_width_scaling_when_no_case_pts(self):
        # CLI fallback: no case_pts → scale by full PNG width.
        # 240 * (40/60) = 160; watch.width=200 → scale=0.8; new_w=160
        params = base_params(case_pts=None)
        result = compose(make_model(), make_watch(), params)
        self.assertIsNotNone(result)
        self.assertEqual(result.watch_layer.width, 160)


class GuardClauseTests(unittest.TestCase):
    """compose() must return None on missing/invalid essentials."""

    def test_no_model(self):
        self.assertIsNone(compose(None, make_watch(), base_params()))

    def test_no_watch(self):
        self.assertIsNone(compose(make_model(), None, base_params()))

    def test_no_watch_center(self):
        self.assertIsNone(compose(make_model(), make_watch(),
                                  base_params(watch_center=None)))

    def test_only_one_wrist_point(self):
        self.assertIsNone(compose(make_model(), make_watch(),
                                  base_params(wrist_pts=[(0, 0)])))

    def test_zero_case_mm(self):
        self.assertIsNone(compose(make_model(), make_watch(),
                                  base_params(case_mm=0)))

    def test_zero_wrist_mm(self):
        self.assertIsNone(compose(make_model(), make_watch(),
                                  base_params(wrist_mm=0)))


class StrapCropBoundsTests(unittest.TestCase):
    """When strap_above/below would underflow/overflow watch height,
    the crop should clamp without raising."""

    def test_strap_above_clamps_to_zero(self):
        # 200mm strap above on a 40mm case → would crop above y=0
        params = base_params(strap_above_mm=200.0, strap_below_mm=10.0)
        result = compose(make_model(), make_watch(), params)
        self.assertIsNotNone(result)

    def test_strap_below_clamps_to_height(self):
        params = base_params(strap_above_mm=10.0, strap_below_mm=200.0)
        result = compose(make_model(), make_watch(), params)
        self.assertIsNotNone(result)

    def test_strap_too_small_falls_back_to_no_crop(self):
        # If crop_bot - crop_top < 4, the crop branch is skipped.
        # Force this by making strap_above hugely negative-ish via case position.
        # Simplest: tiny strap above and below (zero); case_h still defines crop range.
        params = base_params(strap_above_mm=0.0, strap_below_mm=0.0,
                             case_h_mm=40.0)
        result = compose(make_model(), make_watch(), params)
        self.assertIsNotNone(result)


class MaskTests(unittest.TestCase):
    """Mask is L-mode, model-sized, 255 where watch alpha > 128."""

    def test_mask_is_model_sized(self):
        model = make_model(800, 1200)
        params = base_params()
        result = compose(model, make_watch(), params)
        self.assertEqual(result.mask.size, model.size)
        self.assertEqual(result.mask.mode, "L")

    def test_mask_thresholds_at_128(self):
        # Build a watch with known mid-alpha and full-alpha pixels.
        watch = Image.new("RGBA", (200, 300), (0, 0, 0, 0))
        # Top half: alpha 100 (below threshold) → mask should be 0
        # Bottom half: alpha 200 (above threshold) → mask should be 255
        for y in range(300):
            for x in range(200):
                a = 100 if y < 150 else 200
                watch.putpixel((x, y), (200, 200, 200, a))
        # Use no case_pts → CLI fallback → no crop → preserves the alpha bands
        params = base_params(case_pts=None, bend=0.0, rotation=0.0, shadow=False)
        result = compose(make_model(), watch, params)
        # Sample mask pixels in the watch region
        px, py = result.paste_xy
        wlw, wlh = result.watch_layer.size
        # Top quarter of watch (alpha 100 → mask 0)
        self.assertEqual(result.mask.getpixel((px + wlw // 2, py + wlh // 5)), 0)
        # Bottom quarter of watch (alpha 200 → mask 255)
        self.assertEqual(result.mask.getpixel((px + wlw // 2, py + wlh - wlh // 5)), 255)


class BendSymmetryTests(unittest.TestCase):
    """When top_len == bot_len and bend is non-zero, the per-row shifts
    should be mirror-symmetric about the case center line."""

    def test_bend_zero_is_no_op_dimensions(self):
        # apply_bend always pads horizontally by 2 (pad = 0 + 2). Bend=0 → max_shift=0.
        watch = make_watch()
        out = apply_bend(watch, case_top=80, case_bot=180, bend=0)
        self.assertEqual(out.height, watch.height)
        self.assertEqual(out.width, watch.width + 4)

    def test_symmetric_shifts_when_top_len_equals_bot_len(self):
        # Build a 200x300 watch; case at y=100..200 → top_len = 100, bot_len = 100.
        watch = make_watch(w=200, h=300, case_top=100, case_bot=200)
        # bend=50 → max_shift = 0.5 * 100 * 0.5 = 25
        out = apply_bend(watch, case_top=100, case_bot=200, bend=50)
        # Row at distance d above case_top should shift by same amount as row
        # at distance d below case_bot.
        # Use the leftmost opaque-pixel x as a proxy for row shift.
        def leftmost_opaque(img, y):
            for x in range(img.width):
                if img.getpixel((x, y))[3] > 0:
                    return x
            return None
        # 30px above case_top (y=70) vs 30px below case_bot (y=230)
        upper = leftmost_opaque(out, 70)
        lower = leftmost_opaque(out, 230)
        self.assertIsNotNone(upper)
        self.assertIsNotNone(lower)
        self.assertEqual(upper, lower)

    def test_asymmetric_strap_bends_asymmetrically(self):
        # Long strap above, short strap below. Old code capped max_shift by
        # min(top_len, bot_len) so the long region barely bent; new code lets
        # each region use its own length.
        # 200x500 watch; case at y=300..350 → top_len=300, bot_len=150.
        watch = Image.new("RGBA", (200, 500), (0, 0, 0, 0))
        for y in range(500):
            for x in range(200):
                watch.putpixel((x, y), (200, 200, 200, 255))
        out = apply_bend(watch, case_top=300, case_bot=350, bend=50)
        # Row at very top (y=0): full quadratic falloff above → shift = max_shift_top
        # Row at very bottom (y=499): full falloff below → shift = max_shift_bot
        # max_shift_top = 0.5 * 300 * 0.5 = 75; max_shift_bot = 0.5 * 150 * 0.5 = 37.5
        # Output width = W + 2*pad. The leftmost-opaque-pixel column = pad + actual_shift,
        # so subtract pad to compare actual shifts.
        pad = (out.width - watch.width) // 2

        def leftmost_opaque(img, y):
            for x in range(img.width):
                if img.getpixel((x, y))[3] > 0:
                    return x
            return None

        top_actual = leftmost_opaque(out, 0) - pad
        bot_actual = leftmost_opaque(out, 499) - pad
        # Both must be > 0 (bent) and top should be ~2x bottom (300/150 = 2).
        self.assertGreater(top_actual, 0)
        self.assertGreater(bot_actual, 0)
        self.assertAlmostEqual(top_actual / bot_actual, 2.0, delta=0.1,
                               msg=f"asymmetric bend ratio off: top={top_actual} bot={bot_actual}")


class FlipSkewShadowTests(unittest.TestCase):
    """flip_h, skew_x_deg, shadow_opacity behave as expected."""

    def test_flip_h_mirrors_watch(self):
        # Build an asymmetric watch: opaque on the left half only.
        watch = Image.new("RGBA", (200, 300), (0, 0, 0, 0))
        for y in range(80, 220):
            for x in range(0, 100):
                watch.putpixel((x, y), (200, 200, 200, 255))
        # Compose without flip; sample left half should be opaque.
        params = base_params(case_pts=None, bend=0.0, rotation=0.0,
                             shadow=False, flip_h=False)
        result = compose(make_model(), watch, params)
        px, py = result.paste_xy
        wlw, wlh = result.watch_layer.size
        # Left third opaque, right third transparent.
        self.assertGreater(result.watch_layer.getpixel((wlw // 6, wlh // 2))[3], 0)
        self.assertEqual(result.watch_layer.getpixel((5 * wlw // 6, wlh // 2))[3], 0)

        params_flipped = base_params(case_pts=None, bend=0.0, rotation=0.0,
                                     shadow=False, flip_h=True)
        result_flipped = compose(make_model(), watch, params_flipped)
        wlw2, wlh2 = result_flipped.watch_layer.size
        # After flip, right side opaque and left side transparent.
        self.assertEqual(result_flipped.watch_layer.getpixel((wlw2 // 6, wlh2 // 2))[3], 0)
        self.assertGreater(result_flipped.watch_layer.getpixel((5 * wlw2 // 6, wlh2 // 2))[3], 0)

    def test_skew_x_pads_canvas(self):
        # apply_skew_x should grow the canvas width when angle is non-zero.
        watch = make_watch()
        out_zero = apply_skew_x(watch, 0.0)
        self.assertEqual(out_zero.size, watch.size)  # no-op fast path
        out_skew = apply_skew_x(watch, 20.0)
        self.assertGreater(out_skew.width, watch.width)
        self.assertEqual(out_skew.height, watch.height)

    def test_skew_x_below_threshold_is_noop(self):
        watch = make_watch()
        out = apply_skew_x(watch, 0.05)  # below 0.1° threshold
        self.assertEqual(out.size, watch.size)

    def test_shadow_opacity_changes_output(self):
        # Different shadow_opacity values must produce different composites.
        params_a = base_params(shadow=True, shadow_opacity=0.1, bend=0.0,
                               rotation=0.0)
        params_b = base_params(shadow=True, shadow_opacity=0.9, bend=0.0,
                               rotation=0.0)
        a = compose(make_model(), make_watch(), params_a)
        b = compose(make_model(), make_watch(), params_b)
        self.assertNotEqual(a.image.tobytes(), b.image.tobytes())

    def test_shadow_opacity_zero_matches_no_shadow(self):
        params_zero = base_params(shadow=True, shadow_opacity=0.0, bend=0.0,
                                  rotation=0.0)
        params_off = base_params(shadow=False, bend=0.0, rotation=0.0)
        z = compose(make_model(), make_watch(), params_zero)
        o = compose(make_model(), make_watch(), params_off)
        self.assertEqual(z.image.tobytes(), o.image.tobytes())


if __name__ == "__main__":
    unittest.main()
