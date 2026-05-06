"""Tkinter GUI for scale-correct watch compositing.

Workflow:
    1. Load Model, Load Watch.
    2. On the watch panel (right): click both horizontal edges of the case
       at its widest point. This defines true case width and vertical
       center so strap trim / bend can anchor to the case.
    3. On the model panel (left): Measure wrist mode — click both edges
       of the wrist. Then Place watch mode — click where the watch
       center goes.
    4. Tune case mm, strap trim mm, rotation, bend, skew — preview updates live.
    5. Save composite → writes composite.png + composite_mask.png (binary
       mask of watch region for mask-aware AI tools).
    6. Copy NB2 polish prompt, drop composite into Nano Banana 2.

View controls (both canvases):
    Ctrl+MouseWheel: zoom around cursor (1×–4×)
    Right-click drag: pan
    "Reset view" button: back to fit + center

Run: py gui.py
"""
import os
import tkinter as tk
from tkinter import filedialog, ttk, messagebox
from PIL import Image, ImageTk

from composite_core import CompositeParams, POLISH_PROMPT, compose

MAX_MODEL_W = 720
MAX_MODEL_H = 650
MAX_WATCH_W = 300
MAX_WATCH_H = 400
INFO_PANE_W = 240
ZOOM_MIN = 1.0
ZOOM_MAX = 4.0
ZOOM_STEP = 1.15


class App:
    def __init__(self, root):
        self.root = root
        root.title("Watch Compositor — scale-correct")

        # Image state
        self.model_img = None
        self.watch_img = None
        self.model_path = None
        self.watch_path = None
        self.model_size_bytes = 0
        self.watch_size_bytes = 0
        self._display_model_pil = None  # cached fit-scale model
        self._model_tk = None
        self._watch_tk = None
        self._watch_tk_size = (0, 0)

        # Fit scales (image → fit-to-canvas)
        self.model_fit = 1.0
        self.watch_fit = 1.0

        # Zoom + pan state
        self.model_zoom = 1.0
        self.model_pan = [0, 0]   # canvas-pixel offset of image origin
        self.watch_zoom = 1.0
        self.watch_pan = [0, 0]

        # Marks (in original-image coords)
        self.wrist_pts = []
        self.watch_center = None
        self.case_pts = []

        # Last successful composite (for info pane)
        self._last_result = None

        # Misc
        self._preview_after_id = None
        self._pan_drag = None  # transient drag state

        self._build_ui()

    # ----- UI construction -----
    def _build_ui(self):
        top = ttk.Frame(self.root)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Button(top, text="Load Model", command=self.load_model).pack(side="left")
        ttk.Button(top, text="Load Watch", command=self.load_watch).pack(side="left", padx=4)

        canvases = ttk.Frame(self.root)
        canvases.pack(padx=8, fill="x")

        # Model column
        model_col = ttk.Frame(canvases)
        model_col.pack(side="left", anchor="n")
        self.model_canvas = tk.Canvas(model_col, width=MAX_MODEL_W, height=MAX_MODEL_H,
                                      bg="#222", highlightthickness=0)
        self.model_canvas.pack()
        self._bind_view(self.model_canvas, which="model")
        self.model_canvas.bind("<Button-1>", self.on_model_click)
        model_view = ttk.Frame(model_col)
        model_view.pack(fill="x", pady=(2, 0))
        self.model_zoom_label = ttk.Label(model_view, text="Zoom 100%", width=12)
        self.model_zoom_label.pack(side="left")
        ttk.Button(model_view, text="Reset view",
                   command=lambda: self._reset_view("model")).pack(side="left", padx=(6, 0))
        ttk.Label(model_view, text="(Ctrl+wheel zoom · Shift/middle/right-drag to pan)",
                  foreground="#666").pack(side="left", padx=(8, 0))

        # Watch column
        watch_col = ttk.Frame(canvases)
        watch_col.pack(side="left", padx=(8, 0), anchor="n")
        ttk.Label(watch_col, text="Watch — click both case edges",
                  font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.watch_canvas = tk.Canvas(watch_col, width=MAX_WATCH_W, height=MAX_WATCH_H,
                                      bg="#222", highlightthickness=0)
        self.watch_canvas.pack()
        self._bind_view(self.watch_canvas, which="watch")
        self.watch_canvas.bind("<Button-1>", self.on_watch_click)
        watch_view = ttk.Frame(watch_col)
        watch_view.pack(fill="x", pady=(2, 0))
        self.watch_zoom_label = ttk.Label(watch_view, text="Zoom 100%", width=12)
        self.watch_zoom_label.pack(side="left")
        ttk.Button(watch_view, text="Reset view",
                   command=lambda: self._reset_view("watch")).pack(side="left", padx=(6, 0))
        self.watch_status = tk.StringVar(value="Load a watch PNG, then click case edges.")
        ttk.Label(watch_col, textvariable=self.watch_status, foreground="#555",
                  wraplength=MAX_WATCH_W).pack(anchor="w", pady=(4, 0))
        ttk.Button(watch_col, text="Clear case marks", command=self.clear_case).pack(anchor="w", pady=(4, 0))

        # Info pane
        info_col = ttk.Frame(canvases)
        info_col.pack(side="left", padx=(8, 0), anchor="n")
        info_box = ttk.Labelframe(info_col, text="Info", width=INFO_PANE_W)
        info_box.pack(fill="y", anchor="n")
        info_box.pack_propagate(False)
        self._info_vars = {}
        self._build_info_rows(info_box, [
            ("Model file", "model_file"),
            ("Model size", "model_dims"),
            ("Model bytes", "model_bytes"),
            ("Watch file", "watch_file"),
            ("Watch size", "watch_dims"),
            ("Watch bytes", "watch_bytes"),
            ("─ derived ─", None),
            ("Wrist (px)", "wrist_px"),
            ("Case in PNG (px)", "case_png_px"),
            ("Target case (px)", "target_case"),
            ("Scale factor", "scale_factor"),
            ("Watch layer size", "watch_layer"),
            ("Paste at", "paste_xy"),
        ])

        # Params grid
        params = ttk.Frame(self.root)
        params.pack(fill="x", padx=8, pady=6)

        # Row 0: case W/H, wrist, shadow, shadow opacity
        ttk.Label(params, text="Case W (mm):").grid(row=0, column=0, sticky="e")
        self.case_mm = tk.DoubleVar(value=40.0)
        ttk.Spinbox(params, from_=5, to=60, increment=0.1, textvariable=self.case_mm,
                    width=7).grid(row=0, column=1, padx=4)

        ttk.Label(params, text="Case H (mm):").grid(row=0, column=2, sticky="e", padx=(14, 0))
        self.case_h_mm = tk.DoubleVar(value=40.0)
        ttk.Spinbox(params, from_=5, to=60, increment=0.1, textvariable=self.case_h_mm,
                    width=7).grid(row=0, column=3, padx=4)

        ttk.Label(params, text="Wrist (mm):").grid(row=0, column=4, sticky="e", padx=(14, 0))
        self.wrist_mm = tk.DoubleVar(value=60.0)
        ttk.Spinbox(params, from_=45, to=80, increment=1, textvariable=self.wrist_mm,
                    width=6).grid(row=0, column=5, padx=4)

        self.shadow = tk.BooleanVar(value=True)
        ttk.Checkbutton(params, text="Drop shadow", variable=self.shadow,
                        command=self.update_preview).grid(row=0, column=6, padx=14)

        ttk.Label(params, text="Shadow opacity:").grid(row=0, column=7, sticky="e")
        self.shadow_opacity = tk.DoubleVar(value=0.45)
        ttk.Scale(params, from_=0.0, to=1.0, variable=self.shadow_opacity,
                  length=120, command=lambda _: self._schedule_preview()).grid(
            row=0, column=8, padx=4)
        self.shadow_op_label = ttk.Label(params, text="0.45", width=5)
        self.shadow_op_label.grid(row=0, column=9)

        # Row 1: strap above/below, flip
        ttk.Label(params, text="Strap above (mm):").grid(row=1, column=0, sticky="e", pady=(6, 0))
        self.strap_above_mm = tk.DoubleVar(value=20.0)
        ttk.Spinbox(params, from_=0, to=120, increment=1, textvariable=self.strap_above_mm,
                    width=7).grid(row=1, column=1, padx=4, pady=(6, 0))

        ttk.Label(params, text="Strap below (mm):").grid(row=1, column=2, sticky="e", padx=(14, 0), pady=(6, 0))
        self.strap_below_mm = tk.DoubleVar(value=20.0)
        ttk.Spinbox(params, from_=0, to=120, increment=1, textvariable=self.strap_below_mm,
                    width=7).grid(row=1, column=3, padx=4, pady=(6, 0))

        self.flip_h = tk.BooleanVar(value=False)
        ttk.Checkbutton(params, text="Flip horizontally", variable=self.flip_h,
                        command=self.update_preview).grid(row=1, column=6, padx=14, pady=(6, 0))

        # Row 2: rotation
        ttk.Label(params, text="Rotation:").grid(row=2, column=0, sticky="e", pady=(6, 0))
        self.rotation = tk.DoubleVar(value=0.0)
        ttk.Scale(params, from_=-180, to=180, variable=self.rotation,
                  command=lambda _: self._schedule_preview()).grid(
            row=2, column=1, columnspan=8, sticky="we", padx=4, pady=(6, 0))
        self.rot_label = ttk.Label(params, text="0°", width=5)
        self.rot_label.grid(row=2, column=9, pady=(6, 0))

        # Row 3: bend
        ttk.Label(params, text="Bend:").grid(row=3, column=0, sticky="e", pady=(6, 0))
        self.bend = tk.DoubleVar(value=0.0)
        ttk.Scale(params, from_=-100, to=100, variable=self.bend,
                  command=lambda _: self._schedule_preview()).grid(
            row=3, column=1, columnspan=8, sticky="we", padx=4, pady=(6, 0))
        self.bend_label = ttk.Label(params, text="0", width=5)
        self.bend_label.grid(row=3, column=9, pady=(6, 0))

        # Row 4: skew X
        ttk.Label(params, text="Skew X:").grid(row=4, column=0, sticky="e", pady=(6, 0))
        self.skew_x = tk.DoubleVar(value=0.0)
        ttk.Scale(params, from_=-30, to=30, variable=self.skew_x,
                  command=lambda _: self._schedule_preview()).grid(
            row=4, column=1, columnspan=8, sticky="we", padx=4, pady=(6, 0))
        self.skew_label = ttk.Label(params, text="0°", width=5)
        self.skew_label.grid(row=4, column=9, pady=(6, 0))

        params.columnconfigure(8, weight=1)

        # Mode row
        mode_row = ttk.Frame(self.root)
        mode_row.pack(fill="x", padx=8, pady=4)
        self.mode_var = tk.StringVar(value="wrist")
        ttk.Radiobutton(mode_row, text="A. Measure wrist (click 2 edges on model)",
                        variable=self.mode_var, value="wrist").pack(side="left")
        ttk.Radiobutton(mode_row, text="B. Place watch (click center on model)",
                        variable=self.mode_var, value="place").pack(side="left", padx=14)
        ttk.Button(mode_row, text="Clear model marks", command=self.clear_model).pack(side="left", padx=14)

        self.status_var = tk.StringVar(value="Load a model photo and a watch PNG to begin.")
        ttk.Label(self.root, textvariable=self.status_var, foreground="#333").pack(
            padx=8, pady=(6, 0), anchor="w")

        bot = ttk.Frame(self.root)
        bot.pack(fill="x", padx=8, pady=8)
        ttk.Button(bot, text="Save composite + mask…", command=self.save).pack(side="left")
        ttk.Button(bot, text="Copy NB2 polish prompt", command=self.copy_prompt).pack(side="left", padx=6)

        # Trace numeric inputs
        for var in (self.case_mm, self.case_h_mm, self.wrist_mm,
                    self.strap_above_mm, self.strap_below_mm):
            var.trace_add("write", lambda *_: self._schedule_preview())
        self.rotation.trace_add("write",
            lambda *_: self.rot_label.config(text=f"{self.rotation.get():.0f}°"))
        self.bend.trace_add("write",
            lambda *_: self.bend_label.config(text=f"{self.bend.get():.0f}"))
        self.skew_x.trace_add("write",
            lambda *_: self.skew_label.config(text=f"{self.skew_x.get():.0f}°"))
        self.shadow_opacity.trace_add("write",
            lambda *_: self.shadow_op_label.config(text=f"{self.shadow_opacity.get():.2f}"))

        self._refresh_info()

    def _build_info_rows(self, parent, rows):
        """Build a grid of label/value rows in the info pane."""
        for i, (label, key) in enumerate(rows):
            if key is None:
                ttk.Label(parent, text=label, foreground="#888").grid(
                    row=i, column=0, columnspan=2, sticky="w", padx=6, pady=(8, 2))
                continue
            ttk.Label(parent, text=label, foreground="#444").grid(
                row=i, column=0, sticky="w", padx=6, pady=1)
            v = tk.StringVar(value="—")
            self._info_vars[key] = v
            ttk.Label(parent, textvariable=v, foreground="#000").grid(
                row=i, column=1, sticky="w", padx=(0, 6), pady=1)

    # ----- View binding (zoom + pan) -----
    def _bind_view(self, canvas, which):
        canvas.bind("<MouseWheel>",
                    lambda e, w=which: self._on_wheel(e, w))
        # Three pan methods (whichever is most natural on your input device).
        canvas.bind("<Shift-ButtonPress-1>",
                    lambda e, w=which: self._pan_start(e, w))
        canvas.bind("<Shift-B1-Motion>",
                    lambda e, w=which: self._pan_move(e, w))
        canvas.bind("<Shift-ButtonRelease-1>", lambda _e: setattr(self, "_pan_drag", None))
        canvas.bind("<ButtonPress-2>",
                    lambda e, w=which: self._pan_start(e, w))
        canvas.bind("<B2-Motion>",
                    lambda e, w=which: self._pan_move(e, w))
        canvas.bind("<ButtonRelease-2>", lambda _e: setattr(self, "_pan_drag", None))
        canvas.bind("<ButtonPress-3>",
                    lambda e, w=which: self._pan_start(e, w))
        canvas.bind("<B3-Motion>",
                    lambda e, w=which: self._pan_move(e, w))
        canvas.bind("<ButtonRelease-3>", lambda _e: setattr(self, "_pan_drag", None))

    def _on_wheel(self, event, which):
        # Only zoom if Ctrl is held; otherwise let it bubble (no-op here).
        if not (event.state & 0x0004):  # Ctrl
            return
        zoom_attr = f"{which}_zoom"
        pan_attr = f"{which}_pan"
        fit = self.model_fit if which == "model" else self.watch_fit
        old_zoom = getattr(self, zoom_attr)
        new_zoom = old_zoom * (ZOOM_STEP if event.delta > 0 else 1 / ZOOM_STEP)
        new_zoom = max(ZOOM_MIN, min(ZOOM_MAX, new_zoom))
        if new_zoom == old_zoom:
            return
        # Keep the orig-image point under the cursor pinned across zoom change.
        pan = getattr(self, pan_attr)
        eff_old = fit * old_zoom
        eff_new = fit * new_zoom
        orig_x = (event.x - pan[0]) / eff_old if eff_old else 0
        orig_y = (event.y - pan[1]) / eff_old if eff_old else 0
        pan[0] = int(round(event.x - orig_x * eff_new))
        pan[1] = int(round(event.y - orig_y * eff_new))
        setattr(self, zoom_attr, new_zoom)
        if which == "model":
            self.update_preview()
        else:
            self.render_watch_canvas()
        self._refresh_info()

    def _pan_start(self, event, which):
        pan = getattr(self, f"{which}_pan")
        self._pan_drag = (which, event.x, event.y, pan[0], pan[1])

    def _pan_move(self, event, which):
        if not self._pan_drag or self._pan_drag[0] != which:
            return
        _, sx, sy, opx, opy = self._pan_drag
        pan = getattr(self, f"{which}_pan")
        pan[0] = opx + (event.x - sx)
        pan[1] = opy + (event.y - sy)
        if which == "model":
            self.update_preview()
        else:
            self.render_watch_canvas()

    def _reset_view(self, which):
        setattr(self, f"{which}_zoom", 1.0)
        setattr(self, f"{which}_pan", [0, 0])
        if which == "model":
            self.update_preview()
        else:
            self.render_watch_canvas()
        self._refresh_info()

    # ----- Debounced preview -----
    def _schedule_preview(self):
        if self._preview_after_id is not None:
            self.root.after_cancel(self._preview_after_id)
        self._preview_after_id = self.root.after(50, self._fire_preview)

    def _fire_preview(self):
        self._preview_after_id = None
        self.update_preview()

    # ----- Loaders -----
    def load_model(self):
        path = filedialog.askopenfilename(
            title="Select model photo",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.webp"), ("All", "*.*")])
        if not path:
            return
        self.model_img = Image.open(path).convert("RGBA")
        self.model_path = path
        try:
            self.model_size_bytes = os.path.getsize(path)
        except OSError:
            self.model_size_bytes = 0
        self._rebuild_display_model()
        self.wrist_pts = []
        self.watch_center = None
        self.model_zoom = 1.0
        self.model_pan = [0, 0]
        self.mode_var.set("wrist")
        self.update_preview()

    def _rebuild_display_model(self):
        w, h = self.model_img.size
        self.model_fit = min(MAX_MODEL_W / w, MAX_MODEL_H / h, 1.0)
        disp_w = max(1, int(w * self.model_fit))
        disp_h = max(1, int(h * self.model_fit))
        self._display_model_pil = self.model_img.resize((disp_w, disp_h), Image.LANCZOS)

    def load_watch(self):
        path = filedialog.askopenfilename(
            title="Select watch PNG (transparent bg preferred)",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.webp"), ("All", "*.*")])
        if not path:
            return
        self.watch_img = Image.open(path).convert("RGBA")
        self.watch_path = path
        try:
            self.watch_size_bytes = os.path.getsize(path)
        except OSError:
            self.watch_size_bytes = 0
        self.case_pts = []
        self.watch_zoom = 1.0
        self.watch_pan = [0, 0]
        self._rebuild_display_watch()
        self.render_watch_canvas()
        self.update_preview()

    def _rebuild_display_watch(self):
        w, h = self.watch_img.size
        self.watch_fit = min(MAX_WATCH_W / w, MAX_WATCH_H / h, 1.0)

    def _make_watch_display_pil(self):
        """Return the watch image scaled to fit_scale * watch_zoom for display."""
        if self.watch_img is None:
            return None
        eff = self.watch_fit * self.watch_zoom
        w, h = self.watch_img.size
        return self.watch_img.resize(
            (max(1, int(w * eff)), max(1, int(h * eff))), Image.LANCZOS)

    # ----- Click handlers -----
    def on_model_click(self, event):
        if self.model_img is None:
            return
        if event.state & 0x0001:  # Shift held — Shift+drag is reserved for pan.
            return
        eff = self.model_fit * self.model_zoom
        if eff <= 0:
            return
        ox = (event.x - self.model_pan[0]) / eff
        oy = (event.y - self.model_pan[1]) / eff
        if self.mode_var.get() == "wrist":
            if len(self.wrist_pts) >= 2:
                self.wrist_pts = []
            self.wrist_pts.append((ox, oy))
            if len(self.wrist_pts) == 2:
                self.mode_var.set("place")
        else:
            self.watch_center = (ox, oy)
        self.update_preview()

    def on_watch_click(self, event):
        if self.watch_img is None:
            return
        if event.state & 0x0001:  # Shift held — Shift+drag is reserved for pan.
            return
        eff = self.watch_fit * self.watch_zoom
        if eff <= 0:
            return
        ox = (event.x - self.watch_pan[0]) / eff
        oy = (event.y - self.watch_pan[1]) / eff
        if len(self.case_pts) >= 2:
            self.case_pts = []
        self.case_pts.append((ox, oy))
        self.render_watch_canvas()
        self.update_preview()

    def clear_model(self):
        self.wrist_pts = []
        self.watch_center = None
        self.update_preview()

    def clear_case(self):
        self.case_pts = []
        self.render_watch_canvas()
        self.update_preview()

    # ----- Measurement helpers -----
    def wrist_px(self):
        if len(self.wrist_pts) != 2:
            return None
        (x1, y1), (x2, y2) = self.wrist_pts
        return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5

    def case_px(self):
        if len(self.case_pts) != 2:
            return None
        (x1, y1), (x2, y2) = self.case_pts
        return ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5

    def _safe_get(self, var, default=None):
        try:
            return var.get()
        except tk.TclError:
            return default

    # ----- Watch canvas render -----
    def render_watch_canvas(self):
        self.watch_canvas.delete("all")
        if self.watch_img is None:
            self.watch_status.set("No watch loaded.")
            self.watch_zoom_label.config(text=f"Zoom {int(self.watch_zoom * 100)}%")
            return
        disp = self._make_watch_display_pil()
        self._watch_tk = ImageTk.PhotoImage(disp)
        self._watch_tk_size = disp.size
        self.watch_canvas.create_image(self.watch_pan[0], self.watch_pan[1],
                                       anchor="nw", image=self._watch_tk)
        self.watch_zoom_label.config(text=f"Zoom {int(self.watch_zoom * 100)}%")
        eff = self.watch_fit * self.watch_zoom
        for ox, oy in self.case_pts:
            dx = ox * eff + self.watch_pan[0]
            dy = oy * eff + self.watch_pan[1]
            self.watch_canvas.create_oval(dx - 5, dy - 5, dx + 5, dy + 5,
                                          outline="#0cf", width=2)
        if len(self.case_pts) == 2:
            a, b = self.case_pts
            self.watch_canvas.create_line(
                a[0] * eff + self.watch_pan[0], a[1] * eff + self.watch_pan[1],
                b[0] * eff + self.watch_pan[0], b[1] * eff + self.watch_pan[1],
                fill="#0cf", width=2)
            cp = self.case_px()
            self.watch_status.set(
                f"Case width in PNG: {cp:.0f}px. Click again to re-measure.\n"
                f"Tip: click at the case's widest horizontal line.")
        elif len(self.case_pts) == 1:
            self.watch_status.set("Now click the other case edge.")
        else:
            self.watch_status.set("Click both horizontal edges of the case "
                                  "at its widest point.")

    # ----- Core compositing -----
    def _build_params(self, model_coord_scale=1.0):
        s = model_coord_scale
        return CompositeParams(
            case_mm=self._safe_get(self.case_mm, 0) or 0,
            wrist_mm=self._safe_get(self.wrist_mm, 0) or 0,
            watch_center=(self.watch_center[0] * s, self.watch_center[1] * s) if self.watch_center else None,
            wrist_pts=[(x * s, y * s) for x, y in self.wrist_pts],
            case_h_mm=self._safe_get(self.case_h_mm, 0) or 0,
            strap_above_mm=self._safe_get(self.strap_above_mm, 20.0) or 0.0,
            strap_below_mm=self._safe_get(self.strap_below_mm, 20.0) or 0.0,
            rotation=self._safe_get(self.rotation, 0) or 0,
            bend=self._safe_get(self.bend, 0) or 0,
            shadow=bool(self.shadow.get()),
            case_pts=list(self.case_pts) if self.case_pts else None,
            flip_h=bool(self.flip_h.get()),
            skew_x_deg=self._safe_get(self.skew_x, 0.0) or 0.0,
            shadow_opacity=self._safe_get(self.shadow_opacity, 0.45) or 0.45,
        )

    def make_composite(self):
        """Full-resolution composite for save(). Returns CompositeResult or None."""
        if self.model_img is None or self.watch_img is None:
            return None
        return compose(self.model_img, self.watch_img, self._build_params())

    def _make_preview_composite(self):
        """Display-scale composite for the live preview (at fit scale, pre-zoom).
        Returns a display-sized PIL Image, or None if state is incomplete."""
        if self.model_img is None or self.watch_img is None:
            return None
        if self._display_model_pil is None:
            return None
        params = self._build_params(model_coord_scale=self.model_fit)
        result = compose(self._display_model_pil, self.watch_img, params)
        return result.image if result else None

    # ----- Preview -----
    def update_preview(self):
        if self.model_img is None:
            self.model_canvas.delete("all")
            self.model_zoom_label.config(text=f"Zoom {int(self.model_zoom * 100)}%")
            self._update_status()
            self._refresh_info()
            return

        # Build composite at fit scale, then upscale for zoom display.
        base = self._make_preview_composite() or self._display_model_pil
        if self.model_zoom != 1.0:
            disp = base.resize(
                (max(1, int(base.width * self.model_zoom)),
                 max(1, int(base.height * self.model_zoom))),
                Image.BILINEAR)
        else:
            disp = base

        self._model_tk = ImageTk.PhotoImage(disp)
        self.model_canvas.delete("all")
        self.model_canvas.create_image(self.model_pan[0], self.model_pan[1],
                                       anchor="nw", image=self._model_tk)
        self.model_zoom_label.config(text=f"Zoom {int(self.model_zoom * 100)}%")

        eff = self.model_fit * self.model_zoom
        for ox, oy in self.wrist_pts:
            dx = ox * eff + self.model_pan[0]
            dy = oy * eff + self.model_pan[1]
            self.model_canvas.create_oval(dx - 5, dy - 5, dx + 5, dy + 5,
                                          outline="#0f0", width=2)
        if len(self.wrist_pts) == 2:
            a, b = self.wrist_pts
            self.model_canvas.create_line(
                a[0] * eff + self.model_pan[0], a[1] * eff + self.model_pan[1],
                b[0] * eff + self.model_pan[0], b[1] * eff + self.model_pan[1],
                fill="#0f0", width=2)
        if self.watch_center:
            dx = self.watch_center[0] * eff + self.model_pan[0]
            dy = self.watch_center[1] * eff + self.model_pan[1]
            self.model_canvas.create_oval(dx - 6, dy - 6, dx + 6, dy + 6,
                                          outline="#f80", width=2)

        self._update_status()
        self._refresh_info()

    def _update_status(self):
        parts = []
        wp = self.wrist_px()
        if wp:
            parts.append(f"wrist {wp:.0f}px")
        cp = self.case_px()
        if cp:
            parts.append(f"case-in-PNG {cp:.0f}px")
        else:
            parts.append("no case marks")
        try:
            if wp:
                target = wp * (self.case_mm.get() / self.wrist_mm.get())
                parts.append(f"→ case on wrist {target:.0f}px")
        except (tk.TclError, ZeroDivisionError):
            pass
        try:
            parts.append(f"strap {self.strap_above_mm.get():.0f}/{self.strap_below_mm.get():.0f}mm")
        except tk.TclError:
            pass
        try:
            b = self.bend.get()
            if abs(b) > 0.5:
                parts.append(f"bend {b:.0f}")
            sk = self.skew_x.get()
            if abs(sk) > 0.5:
                parts.append(f"skew {sk:.0f}°")
        except tk.TclError:
            pass
        if self.flip_h.get():
            parts.append("flipped")
        if self.watch_center:
            parts.append(f"center ({self.watch_center[0]:.0f}, {self.watch_center[1]:.0f})")
        self.status_var.set("  |  ".join(parts) or
                            "Load a model photo and a watch PNG to begin.")

    # ----- Info pane -----
    def _refresh_info(self):
        v = self._info_vars

        def set_(k, val):
            if k in v:
                v[k].set(val)

        set_("model_file", _short(self.model_path))
        set_("model_dims", f"{self.model_img.width}×{self.model_img.height}"
             if self.model_img else "—")
        set_("model_bytes", _bytes(self.model_size_bytes))
        set_("watch_file", _short(self.watch_path))
        set_("watch_dims", f"{self.watch_img.width}×{self.watch_img.height}"
             if self.watch_img else "—")
        set_("watch_bytes", _bytes(self.watch_size_bytes))

        wp = self.wrist_px()
        cp = self.case_px()
        set_("wrist_px", f"{wp:.0f}" if wp else "—")
        set_("case_png_px", f"{cp:.0f}" if cp else "—")

        target = None
        try:
            if wp and self.case_mm.get() > 0 and self.wrist_mm.get() > 0:
                target = wp * (self.case_mm.get() / self.wrist_mm.get())
        except tk.TclError:
            pass
        set_("target_case", f"{target:.0f}" if target else "—")

        if target and cp:
            set_("scale_factor", f"{target / cp:.3f}")
        elif target and self.watch_img:
            set_("scale_factor", f"{target / self.watch_img.width:.3f} (PNG-w)")
        else:
            set_("scale_factor", "—")

        # Live full-res numbers from the last preview composite.
        # Preview is built at fit scale, so multiply by 1/model_fit to project to full res.
        try:
            if self._display_model_pil is not None and self.watch_img is not None:
                params = self._build_params(model_coord_scale=self.model_fit)
                r = compose(self._display_model_pil, self.watch_img, params)
                if r and self.model_fit > 0:
                    inv = 1.0 / self.model_fit
                    wlw = int(r.watch_layer.width * inv)
                    wlh = int(r.watch_layer.height * inv)
                    set_("watch_layer", f"{wlw}×{wlh}")
                    set_("paste_xy",
                         f"({int(r.paste_xy[0] * inv)}, {int(r.paste_xy[1] * inv)})")
                else:
                    set_("watch_layer", "—")
                    set_("paste_xy", "—")
            else:
                set_("watch_layer", "—")
                set_("paste_xy", "—")
        except Exception:
            set_("watch_layer", "—")
            set_("paste_xy", "—")

    # ----- Save -----
    def save(self):
        result = self.make_composite()
        if result is None:
            messagebox.showwarning(
                "Not ready",
                "Need: model + watch images, 2 wrist points, and a placed watch center.\n"
                "(Case edge marks on the watch are strongly recommended for correct scale.)")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".png", initialfile="composite.png",
            filetypes=[("PNG", "*.png"), ("JPEG", "*.jpg"), ("All", "*.*")])
        if not path:
            return
        if path.lower().endswith((".jpg", ".jpeg")):
            result.image.convert("RGB").save(path, quality=95)
        else:
            result.image.save(path)

        base, _ = os.path.splitext(path)
        mask_path = f"{base}_mask.png"
        result.mask.save(mask_path)

        self.status_var.set(f"Saved {os.path.basename(path)} + {os.path.basename(mask_path)}")

    def copy_prompt(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(POLISH_PROMPT)
        self.root.update()
        self.status_var.set("NB2 polish prompt copied — paste into Nano Banana 2 with your composite.")


def _short(path, n=22):
    if not path:
        return "—"
    name = os.path.basename(path)
    return name if len(name) <= n else name[:n - 1] + "…"


def _bytes(n):
    if not n:
        return "—"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
