"""Scale-correct watch compositing for model photos.

Usage example:
    py compose.py --model model.jpg --watch watch.png \
        --watch-mm 40 --wrist-px 240 --x 520 --y 800 --rotate 5

Defaults assume 60mm wrist width. Pass --wrist-mm 55 for slim, 65 for larger.

Note: the CLI has no case-edge measurement, so it scales by the full watch
PNG width (assumes the case fills the PNG horizontally). For more accurate
scaling on watches with strap extending past the case, use gui.py.
"""
import argparse
import os
import sys
from PIL import Image

from composite_core import CompositeParams, POLISH_PROMPT, compose

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", required=True, help="Model photo (wrist visible, empty)")
    p.add_argument("--watch", required=True, help="Watch PNG, transparent bg preferred")
    p.add_argument("--watch-mm", type=float, required=True, help="Watch case diameter in mm (from spec sheet)")
    p.add_argument("--wrist-mm", type=float, default=60.0, help="Assumed wrist width mm (55 slim / 60 default / 65 larger)")
    p.add_argument("--wrist-px", type=int, required=True, help="Measured wrist width in pixels on the model photo")
    p.add_argument("--x", type=int, required=True, help="X pixel of watch center on the model photo")
    p.add_argument("--y", type=int, required=True, help="Y pixel of watch center on the model photo")
    p.add_argument("--rotate", type=float, default=0.0, help="Watch rotation in degrees (match wrist angle)")
    p.add_argument("--skew-x", type=float, default=0.0, help="Horizontal skew in degrees (-30..30)")
    p.add_argument("--flip", action="store_true", help="Mirror the watch horizontally (left/right wrist swap)")
    p.add_argument("--no-shadow", action="store_true", help="Skip the soft drop shadow")
    p.add_argument("--shadow-opacity", type=float, default=0.45, help="Shadow opacity 0..1 (default 0.45)")
    p.add_argument("--out", default="composite.png", help="Output path (default composite.png)")
    p.add_argument("--no-open", action="store_true", help="Don't auto-open the result")
    return p.parse_args()


def main():
    args = parse_args()

    model = Image.open(args.model).convert("RGBA")
    watch = Image.open(args.watch).convert("RGBA")

    params = CompositeParams(
        case_mm=args.watch_mm,
        wrist_mm=args.wrist_mm,
        watch_center=(args.x, args.y),
        wrist_pts=[(0.0, 0.0), (float(args.wrist_px), 0.0)],
        rotation=args.rotate,
        shadow=not args.no_shadow,
        case_pts=None,  # CLI: no case-edge measurement → fallback to PNG-width scaling
        flip_h=args.flip,
        skew_x_deg=args.skew_x,
        shadow_opacity=args.shadow_opacity,
    )

    result = compose(model, watch, params)
    if result is None:
        sys.exit("compose failed: check --watch-mm, --wrist-mm, --wrist-px are all > 0")

    if args.out.lower().endswith((".jpg", ".jpeg")):
        result.image.convert("RGB").save(args.out, quality=95)
    else:
        result.image.save(args.out)

    print(f"Wrote {args.out}")
    print(f"  Watch scaled to {result.watch_layer.width}px wide  "
          f"(case {args.watch_mm}mm / wrist {args.wrist_mm}mm)")
    print(f"  Placed at center ({args.x}, {args.y}), rotated {args.rotate}°")
    print()
    print("Next step — drag the output into Nano Banana 2 with this prompt:")
    print()
    print(POLISH_PROMPT)

    if not args.no_open and sys.platform == "win32":
        os.startfile(os.path.abspath(args.out))


if __name__ == "__main__":
    main()
