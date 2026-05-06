# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Running

- GUI: `py gui.py` (Tkinter; no args)
- CLI: `py compose.py --model model.jpg --watch watch.png --watch-mm 40 --wrist-px 240 --x 520 --y 800`
- Tests: `py -m unittest discover -s tests` (stdlib only; pytest also discovers them)

Dependencies: Pillow only (`pip install pillow`). Tkinter ships with the Windows Python installer. No lint config, no package layout — three top-level scripts and a `tests/` directory.

## What this does

Composites a watch PNG onto a model's wrist photo at **physically correct scale**, then writes the result for downstream AI polish in Nano Banana 2 (NB2). `composite_core.POLISH_PROMPT` is the single source of truth for the prompt — both the GUI's "Copy NB2 polish prompt" button and the CLI's stdout banner read from it.

## Architecture

Three files, one shared core:

- **`composite_core.py`** — pure pipeline, no Tk, no I/O. Exports `CompositeParams` (dataclass of all numeric inputs), `compose(model, watch, params) -> CompositeResult | None`, the lower-level `apply_bend`, and `POLISH_PROMPT`. This is where compositing math lives. Both `gui.py` and `compose.py` are thin wrappers around it.
- **`gui.py`** — Tkinter UI. Builds a `CompositeParams` from `tk.Var` widgets and calls `compose()`. Handles all interactive bits (clicks → `wrist_pts` / `case_pts` / `watch_center`, sliders → rotation / bend, etc.). The UI never reimplements the pipeline.
- **`compose.py`** — argparse CLI. Translates flags into a `CompositeParams` and calls `compose()`. The CLI has no case-edge measurement, so it always passes `case_pts=None`, which makes `compose()` fall back to scaling by full watch-PNG width.

When changing compositing math, edit `composite_core.py`. The GUI and CLI inherit the change automatically.

## Scale model (the central idea)

The size of the watch on the model is derived from real-world millimetres, not pixel guesswork:

```
target_case_px = wrist_px * (case_mm / wrist_mm)
scale_factor   = target_case_px / case_px_in_watch_png   # if case_pts known
                 target_case_px / watch.width            # CLI fallback
```

- `wrist_mm` defaults to 60 (slim 55 / large 65). It's the only unmeasurable input — all other mm values come from the watch spec sheet.
- `wrist_px` is computed from `wrist_pts` (GUI: 2 clicks on the model canvas; CLI: synthesized from `--wrist-px` as `[(0,0), (wrist_px, 0)]`).
- `case_px_in_watch_png` is computed from `case_pts` (GUI only: 2 clicks at the case's widest horizontal line). Without these clicks the GUI silently falls back to scaling by full PNG width — wrong for any watch whose strap extends past the case.

## Pipeline order in `compose()`

Order matters; reordering will produce subtly different output:

1. **Strap crop** — using case-edge marks + `case_h_mm` + `strap_above_mm`/`strap_below_mm`, crop the watch PNG to only the desired strap length *before* scaling. Anchored to the case center, not the PNG center. Skipped when `case_pts` is None or when the resulting crop would be <4 px tall.
2. **Scale** to `target_case_px` derived from wrist measurement.
3. **Bend** (`apply_bend`) — per-row horizontal shift in the strap regions only; shift grows quadratically with distance from the case edges. Case rows are untouched. Pads the canvas to avoid clipping. Only runs when `|bend| > 0.5` *and* case-edge marks are set.
4. **Rotate** with `expand=True`.
5. **Paste** centered on `watch_center`, with an optional Gaussian-blur drop shadow at offset (+4, +8) and 45% alpha.

`compose()` also returns a model-sized `mask` (alpha thresholded at 128) so the GUI's `save()` can dump `<name>_mask.png` without recomputing.

## GUI-specific gotchas

- Two interaction modes drive the model canvas (`mode_var`): `wrist` (collect 2 points, auto-flips to `place` after second click) and `place` (single point sets `watch_center`). The watch canvas always collects 2 case-edge points.
- Coordinate handling: clicks are stored in **original-image coordinates** by dividing by the per-canvas scale (`model_scale`, `watch_scale`). Both canvases fit-to-box via `MAX_*` constants without upscaling.
- All Tk variable reads when building `CompositeParams` go through `_safe_get` because spinboxes can be transiently empty during typing and raise `TclError`.
