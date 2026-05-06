# FEATURES

A scale-correct watch compositor for marketing/listing photography. Pastes a watch PNG onto a model's wrist photo at physically-correct size derived from real-world millimetres, then hands off to Nano Banana 2 (NB2) for AI polish.

## Surfaces

- **GUI** (`py gui.py`) — Tkinter, full interactive workflow.
- **CLI** (`py compose.py …`) — scriptable, no case-edge measurement.
- **Library** (`composite_core`) — pure, Tk-free pipeline both surfaces share.
- **Tests** (`py -m unittest discover -s tests`) — stdlib `unittest`, also pytest-discoverable.

## Core pipeline (`composite_core.compose`)

- Physically-correct scale: `target_case_px = wrist_px × (case_mm / wrist_mm)`.
- Two scaling paths:
  - **Case-edge marks present** → scale by measured case width in the watch PNG.
  - **No case marks** (CLI fallback) → scale by full watch-PNG width.
- **Strap crop** before scaling, anchored to the case center, using `case_h_mm` + `strap_above_mm` + `strap_below_mm`. Skipped if marks missing or crop would be < 4px tall.
- **Flip horizontal**: `flip_h` mirrors the watch left/right (for a left-wrist photo).
- **Bend** (`apply_bend`): per-row horizontal shift in strap regions only; case rows untouched. Quadratic falloff from each case edge. Asymmetric straps bend correctly (each region scales by its own length, not the shorter one). Output canvas auto-padded to avoid clipping. Vectorized with NumPy. Only runs when `|bend| > 0.5` *and* case marks exist.
- **Skew X** (`apply_skew_x`): horizontal shear pivoted on the vertical center, in degrees. Pads the canvas to avoid clipping. Only runs when `|skew_x_deg| ≥ 0.1`.
- **Rotation** with `expand=True` (no clipping at angle).
- **Centered paste** at `watch_center`.
- **Optional drop shadow**: Gaussian blur of the watch alpha at configurable opacity (`shadow_opacity`, 0..1, default 0.45), offset (+4, +8). Blur radius scales with watch width.
- **Mask output**: model-sized L-mode mask, 255 where watch alpha > 128, for downstream mask-aware AI tools.
- Square-case fallback: `case_h_mm = 0` reuses `case_mm`.
- Validates inputs and returns `None` cleanly when missing/invalid.

Pipeline order: strap crop → scale → flip → bend → skew → rotate → paste (+ shadow).

## GUI (`gui.py`)

### Loading
- Load model photo (jpg/jpeg/png/webp).
- Load watch image (png/jpg/jpeg/webp).
- Display-scale caches built once on load; preview never re-LANCZOSes the full-res model.

### Measurement & placement
- **Watch panel**: click both horizontal edges of the case at its widest line; live readout of case-in-PNG px. Re-click to re-measure. "Clear case marks" button.
- **Model panel**, two modes:
  - *A. Measure wrist* — click both wrist edges (auto-flips to mode B after the 2nd click).
  - *B. Place watch* — click sets the watch center.
- "Clear model marks" button.
- Visual overlays: green wrist line/dots, blue case-edge marks, orange watch-center dot.

### View controls (both canvases)
- **Ctrl+MouseWheel**: zoom in/out (1×–4×), pinned to the cursor position.
- **Pan when zoomed** — three equivalent gestures: **Shift+left drag**, **middle-click drag**, or **right-click drag**.
- **"Reset view" button**: back to fit + center.
- Live "Zoom NNN%" indicator under each canvas.

### Tunables
- Case W (mm), Case H (mm), Wrist (mm) spinboxes.
- Strap above (mm), Strap below (mm) spinboxes.
- Rotation slider (−180° … +180°) with live numeric label.
- Bend slider (−100 … +100) with live numeric label.
- **Skew X slider** (−30° … +30°) with live numeric label.
- **Flip horizontally** checkbox.
- Drop shadow on/off checkbox.
- **Shadow opacity slider** (0.00 … 1.00) with live numeric label.

### Info pane
A right-side panel showing:
- Model file name, dimensions, file size.
- Watch file name, dimensions, file size.
- Derived: wrist px, case-in-PNG px, target case px on wrist, scale factor, watch-layer size after transform, paste position.

### Live preview
- Display-scale composite re-rendered on every change.
- 50 ms debounced for slider drags / typed input bursts; clicks and the shadow toggle render immediately.
- `_safe_get` shields preview from transient `TclError` while a spinbox is mid-edit.

### Status line
Shows wrist px, case-in-PNG px, derived target case-on-wrist px, strap mm above/below, bend (when non-zero), and watch center coordinates.

### Output
- "Save composite + mask…" — writes `<name>.png` (or `.jpg`, quality 95) plus `<name>_mask.png` binary mask.
- "Copy NB2 polish prompt" — copies `composite_core.POLISH_PROMPT` to the clipboard.
- Guard rail: warns if you try to save before model/watch/wrist/center are all set.

## CLI (`compose.py`)

- Required flags: `--model`, `--watch`, `--watch-mm`, `--wrist-px`, `--x`, `--y`.
- Optional: `--wrist-mm` (default 60), `--rotate`, `--skew-x`, `--flip`, `--no-shadow`, `--shadow-opacity`, `--out` (default `composite.png`), `--no-open`.
- Output format inferred from extension (PNG or JPEG @ q95).
- Prints scaled watch width and the NB2 polish prompt to stdout.
- Auto-opens the result on Windows (suppressible with `--no-open`).
- UTF-8 stdout reconfigure for the prompt banner.
- No case-edge measurement → always uses the PNG-width scaling fallback.

## NB2 (Nano Banana 2) integration

- `POLISH_PROMPT` defined once in `composite_core`; GUI button and CLI banner both read from it.
- The prompt instructs NB2 to preserve the watch (size/position/dial/hands/case) and only improve blending: realistic shadow, lighting match, softened strap-to-wrist edge.
- Mask file pairs with mask-aware AI tools.

## Architecture & dependencies

- Three top-level scripts (`composite_core.py`, `gui.py`, `compose.py`) plus `tests/`.
- Dependencies: Pillow, NumPy. Tkinter ships with the Windows Python installer.
- No package layout, no lint config — intentionally minimal.
- All compositing math lives in `composite_core`; both UIs are thin wrappers.
