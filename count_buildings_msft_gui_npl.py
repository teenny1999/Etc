#!/usr/bin/env python3
"""
"For NPL" GUI: a one-click variant of the building counter tailored to
USEPA HRS Rule Table 6-17 "Population Factor Value" distance rings for the
Air Migration pathway (1/4, 1/2, 1, 2, 3, 4 miles, converted to meters),
plus a fixed 1 km check for the Soil Exposure pathway's se_near_pop1 field
(a plain cumulative count, not one of the 6 mutually-exclusive rings).

Enter only a coordinate (and an editable people-per-building multiplier);
the tool runs all 7 fixed radii in a single pass over the Microsoft
GlobalMLBuildingFootprints tile, shows cumulative/in-ring/estimated
population per row (population is further hand-editable), and can copy
the population values as ready-to-paste "se_near_pop1" and
"air_pop_r1".."air_pop_r6" JSON fields for the HRS Quickscore Thailand
tool.

Reuses the tile-fetch/map-layer helpers from count_buildings_msft_gui.py
and the download/scan core from count_buildings_msft.py unchanged.

Usage:
    python count_buildings_msft_gui_npl.py
"""

import itertools
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

from count_buildings_msft import (
    DEFAULT_CACHE_DIR,
    DEFAULT_DATASET_LINKS_URL,
    run_rings_and_radii,
)
from count_buildings_msft_gui import (
    DEFAULT_LAYER,
    MAP_PX,
    TILE_LAYERS,
    TILE_SIZE,
    QueueWriter,
    choose_zoom,
    fetch_tile,
    lonlat_to_pixel,
    meters_per_pixel,
)

# HRS Rule Table 6-17 Population Factor Value rings for the Air pathway,
# converted from miles (1/4, 1/2, 1, 2, 3, 4) to meters.
NPL_RADII_M = (400, 800, 1600, 3200, 4800, 6400)
NPL_RING_LABELS = (
    "0\u20130.4 \u0e01\u0e21.",
    "0.4\u20130.8 \u0e01\u0e21.",
    "0.8\u20131.6 \u0e01\u0e21.",
    "1.6\u20133.2 \u0e01\u0e21.",
    "3.2\u20134.8 \u0e01\u0e21.",
    "4.8\u20136.4 \u0e01\u0e21.",
)
NPL_JSON_KEYS = (
    "air_pop_r1",
    "air_pop_r2",
    "air_pop_r3",
    "air_pop_r4",
    "air_pop_r5",
    "air_pop_r6",
)
RING_COLORS_HEX = (
    "#d62728",  # red - innermost
    "#ff7f0e",  # orange
    "#bcbd22",  # olive
    "#2ca02c",  # green
    "#1f77b4",  # blue
    "#9467bd",  # purple - outermost
)
DEFAULT_PEOPLE_PER_BUILDING = 3.0

# A fixed, non-editable 1 km check for HRS Soil Exposure's se_near_pop1
# field - a plain cumulative count (not one of the 6 mutually-exclusive
# rings above, since 1000 m doesn't land on any of their boundaries).
EXTRA_RADIUS_M = 1000
EXTRA_RADIUS_LABEL = "1 \u0e01\u0e21. (\u0e2a\u0e33\u0e2b\u0e23\u0e31\u0e1a SE)"
EXTRA_JSON_KEY = "se_near_pop1"
EXTRA_COLOR_HEX = "#7f7f7f"  # neutral gray, distinct from the 6 ring colors

# Display order of the table/map rows: the 1 km row sits between the
# 0.4-0.8 km and 0.8-1.6 km rings, matching where 1000 m actually falls.
ROW_ORDER = ("ring0", "ring1", "extra", "ring2", "ring3", "ring4", "ring5")


def hex_to_rgba(hex_color: str, alpha: int = 230) -> tuple[int, int, int, int]:
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
    return r, g, b, alpha


def build_multi_ring_map_image(
    lat: float,
    lon: float,
    radii,
    colors,
    cache_dir: str,
    layer: str = DEFAULT_LAYER,
) -> Image.Image:
    """Like build_map_image in count_buildings_msft_gui, but draws one
    circle per (radius, color) pair instead of a single ring."""
    max_radius = max(radii)
    zoom = choose_zoom(lat, max_radius, MAP_PX)
    center_x, center_y = lonlat_to_pixel(lat, lon, zoom)
    box_left = center_x - MAP_PX / 2
    box_top = center_y - MAP_PX / 2

    composite = Image.new("RGBA", (MAP_PX, MAP_PX), (222, 222, 222, 255))
    tile_x_min = int(box_left // TILE_SIZE)
    tile_x_max = int((box_left + MAP_PX) // TILE_SIZE)
    tile_y_min = int(box_top // TILE_SIZE)
    tile_y_max = int((box_top + MAP_PX) // TILE_SIZE)

    for tx in range(tile_x_min, tile_x_max + 1):
        for ty in range(tile_y_min, tile_y_max + 1):
            tile = fetch_tile(zoom, tx, ty, cache_dir, layer)
            if tile is None:
                continue
            paste_x = int(tx * TILE_SIZE - box_left)
            paste_y = int(ty * TILE_SIZE - box_top)
            composite.alpha_composite(tile, (paste_x, paste_y))

    draw = ImageDraw.Draw(composite)
    cx, cy = MAP_PX / 2, MAP_PX / 2
    mpp = meters_per_pixel(lat, zoom)
    # Draw from outermost to innermost so the small rings stay legible on top.
    for radius_m, color_hex in reversed(list(zip(radii, colors))):
        radius_px = radius_m / mpp
        draw.ellipse(
            [cx - radius_px, cy - radius_px, cx + radius_px, cy + radius_px],
            outline=hex_to_rgba(color_hex),
            width=2,
        )
    marker_r = 5
    draw.ellipse(
        [cx - marker_r, cy - marker_r, cx + marker_r, cy + marker_r],
        fill=(20, 20, 20, 255),
        outline=(255, 255, 255, 255),
        width=2,
    )

    attribution = TILE_LAYERS[layer]["attribution"]
    text_bbox = draw.textbbox((0, 0), attribution)
    text_w = text_bbox[2] - text_bbox[0]
    text_h = text_bbox[3] - text_bbox[1]
    pad = 4
    draw.rectangle(
        [0, MAP_PX - text_h - 2 * pad, text_w + 2 * pad, MAP_PX],
        fill=(255, 255, 255, 180),
    )
    draw.text((pad, MAP_PX - text_h - pad), attribution, fill=(0, 0, 0, 255))

    return composite.convert("RGB")


# All 7 radii/colors together, for the map overlay (order doesn't matter
# here since build_multi_ring_map_image always draws outermost-first).
ALL_RADII_M = NPL_RADII_M + (EXTRA_RADIUS_M,)
ALL_COLORS_HEX = RING_COLORS_HEX + (EXTRA_COLOR_HEX,)


def history_key(lat: float, lon: float) -> tuple[float, float]:
    return round(lat, 6), round(lon, 6)


def display_rows(ring_counts, cumulative, extra_counts) -> tuple[list[int], list[int]]:
    """Returns (cumulative, in-row) values in ROW_ORDER's display order.
    The extra (1 km) row uses its own cumulative count directly for both
    columns - it is not part of the ring_counts exclusive partition."""
    cum_display = []
    inrow_display = []
    for token in ROW_ORDER:
        if token == "extra":
            cum_display.append(extra_counts[0])
            inrow_display.append(extra_counts[0])
        else:
            idx = int(token[4:])
            cum_display.append(cumulative[idx])
            inrow_display.append(ring_counts[idx])
    return cum_display, inrow_display


class NPLApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("\u0e40\u0e04\u0e23\u0e37\u0e48\u0e2d\u0e07\u0e21\u0e37\u0e2d\u0e19\u0e31\u0e1a\u0e2d\u0e32\u0e04\u0e32\u0e23 \u2014 For NPL")
        root.geometry("1180x820")
        root.minsize(1000, 700)

        self.log_queue: "queue.Queue[str]" = queue.Queue()
        self.map_queue: "queue.Queue[object]" = queue.Queue()
        self.worker_thread: threading.Thread | None = None
        self.current_layer = DEFAULT_LAYER
        self.history: dict[tuple[float, float], dict] = {}
        self.history_order: list[tuple[float, float]] = []
        self.current_key: tuple[float, float] | None = None

        self._build_widgets()
        self.root.after(80, self._drain_queues)

    # ---------------------------------------------------------------- UI --
    def _build_widgets(self) -> None:
        form = ttk.Frame(self.root)
        form.pack(side="top", fill="x", padx=8, pady=6)

        ttk.Label(form, text="\u0e25\u0e30\u0e15\u0e34\u0e08\u0e39\u0e14 (lat):").grid(row=0, column=0, sticky="w")
        self.lat_var = tk.StringVar(value="13.7563")
        lat_entry = ttk.Entry(form, textvariable=self.lat_var, width=16)
        lat_entry.grid(row=0, column=1, padx=(4, 16))
        self._install_context_menu(lat_entry, editable=True)

        ttk.Label(form, text="\u0e25\u0e2d\u0e07\u0e08\u0e34\u0e08\u0e39\u0e14 (lon):").grid(row=0, column=2, sticky="w")
        self.lon_var = tk.StringVar(value="100.5018")
        lon_entry = ttk.Entry(form, textvariable=self.lon_var, width=16)
        lon_entry.grid(row=0, column=3, padx=(4, 16))
        self._install_context_menu(lon_entry, editable=True)

        ttk.Label(form, text="\u0e04\u0e19\u0e15\u0e48\u0e2d\u0e2b\u0e25\u0e31\u0e07 (\u0e04\u0e19/\u0e2b\u0e25\u0e31\u0e07):").grid(row=0, column=4, sticky="w")
        self.people_per_building_var = tk.StringVar(value=str(DEFAULT_PEOPLE_PER_BUILDING))
        ppb_entry = ttk.Entry(form, textvariable=self.people_per_building_var, width=8)
        ppb_entry.grid(row=0, column=5, padx=(4, 16))
        self._install_context_menu(ppb_entry, editable=True)

        self.run_button = ttk.Button(form, text="\u0e04\u0e49\u0e19\u0e2b\u0e32", command=self.on_search)
        self.run_button.grid(row=0, column=6)

        self.status_var = tk.StringVar(
            value="\u0e01\u0e23\u0e2d\u0e01\u0e1e\u0e34\u0e01\u0e31\u0e14\u0e41\u0e25\u0e49\u0e27\u0e01\u0e14 \u201c\u0e04\u0e49\u0e19\u0e2b\u0e32\u201d \u2014 \u0e23\u0e30\u0e1a\u0e1a\u0e08\u0e30\u0e04\u0e49\u0e19\u0e2b\u0e32 7 \u0e23\u0e31\u0e28\u0e21\u0e35\u0e2d\u0e31\u0e15\u0e42\u0e19\u0e21\u0e31\u0e15\u0e34"
        )
        ttk.Label(self.root, textvariable=self.status_var, foreground="#555").pack(
            side="top", anchor="w", padx=8
        )

        body = ttk.Frame(self.root)
        body.pack(side="top", fill="both", expand=True, padx=8, pady=(4, 8))

        # ---- left column: map + layer switch + history -----------------
        left = ttk.Frame(body)
        left.pack(side="left", fill="y", padx=(0, 8))

        map_frame = ttk.LabelFrame(left, text="\u0e41\u0e1c\u0e19\u0e17\u0e35\u0e48 (7 \u0e27\u0e07\u0e23\u0e31\u0e28\u0e21\u0e35)")
        map_frame.pack(side="top")

        layer_row = ttk.Frame(map_frame)
        layer_row.pack(side="top", fill="x", padx=4, pady=(4, 0))
        ttk.Label(layer_row, text="\u0e0a\u0e31\u0e49\u0e19\u0e41\u0e1c\u0e19\u0e17\u0e35\u0e48:").pack(side="left")
        self._layer_label_to_key = {spec["label"]: key for key, spec in TILE_LAYERS.items()}
        self.layer_var = tk.StringVar(value=TILE_LAYERS[DEFAULT_LAYER]["label"])
        layer_combo = ttk.Combobox(
            layer_row,
            textvariable=self.layer_var,
            values=[spec["label"] for spec in TILE_LAYERS.values()],
            state="readonly",
            width=28,
        )
        layer_combo.pack(side="left", padx=(4, 0))
        layer_combo.bind("<<ComboboxSelected>>", self.on_layer_change)

        self.map_label = ttk.Label(map_frame)
        self.map_label.pack(padx=4, pady=4)
        self._placeholder_image = ImageTk.PhotoImage(
            Image.new("RGB", (MAP_PX, MAP_PX), (230, 230, 230))
        )
        self.map_label.configure(image=self._placeholder_image)

        history_frame = ttk.LabelFrame(left, text="\u0e1b\u0e23\u0e30\u0e27\u0e31\u0e15\u0e34\u0e1e\u0e34\u0e01\u0e31\u0e14\u0e17\u0e35\u0e48\u0e04\u0e49\u0e19\u0e41\u0e25\u0e49\u0e27 (\u0e04\u0e25\u0e34\u0e01\u0e40\u0e1e\u0e37\u0e48\u0e2d\u0e2a\u0e25\u0e31\u0e1a\u0e14\u0e39)")
        history_frame.pack(side="top", fill="both", expand=True, pady=(8, 0))
        self.history_list = tk.Listbox(history_frame, height=10, exportselection=False)
        self.history_list.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4)
        history_scroll = ttk.Scrollbar(history_frame, command=self.history_list.yview)
        history_scroll.pack(side="right", fill="y")
        self.history_list.configure(yscrollcommand=history_scroll.set)
        self.history_list.bind("<<ListboxSelect>>", self.on_history_select)

        # ---- right column: ring table + log -----------------------------
        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)

        table_frame = ttk.LabelFrame(
            right, text="\u0e15\u0e32\u0e23\u0e32\u0e07\u0e1b\u0e23\u0e30\u0e0a\u0e32\u0e01\u0e23\u0e15\u0e32\u0e21\u0e27\u0e07\u0e23\u0e31\u0e28\u0e21\u0e35 (Table 6-17 HRS)"
        )
        table_frame.pack(side="top", fill="x")

        headers = (
            "",
            "\u0e27\u0e07\u0e23\u0e31\u0e28\u0e21\u0e35",
            "\u0e2d\u0e32\u0e04\u0e32\u0e23\u0e2a\u0e30\u0e2a\u0e21",
            "\u0e2d\u0e32\u0e04\u0e32\u0e23\u0e43\u0e19\u0e27\u0e07",
            "\u0e1b\u0e23\u0e30\u0e0a\u0e32\u0e01\u0e23 (\u0e41\u0e01\u0e49\u0e44\u0e02\u0e44\u0e14\u0e49)",
        )
        for col, text in enumerate(headers):
            ttk.Label(table_frame, text=text, foreground="#555").grid(
                row=0, column=col, sticky="w", padx=(8 if col == 1 else 4, 4), pady=(4, 2)
            )

        self.cumulative_vars: list[tk.StringVar] = []
        self.inring_vars: list[tk.StringVar] = []
        self.population_vars: list[tk.StringVar] = []
        self.row_tokens = list(ROW_ORDER)
        for i, token in enumerate(self.row_tokens):
            if token == "extra":
                row_label, row_color = EXTRA_RADIUS_LABEL, EXTRA_COLOR_HEX
            else:
                ring_idx = int(token[4:])
                row_label, row_color = NPL_RING_LABELS[ring_idx], RING_COLORS_HEX[ring_idx]

            swatch = tk.Frame(table_frame, width=14, height=14, background=row_color)
            swatch.grid(row=i + 1, column=0, padx=(8, 2), pady=2)
            swatch.grid_propagate(False)

            ttk.Label(table_frame, text=row_label).grid(
                row=i + 1, column=1, sticky="w", padx=4, pady=2
            )

            cum_var = tk.StringVar(value="-")
            cum_entry = tk.Entry(
                table_frame, textvariable=cum_var, state="readonly",
                relief="flat", borderwidth=0, width=9,
            )
            cum_entry.grid(row=i + 1, column=2, sticky="w", padx=4, pady=2)
            self._install_context_menu(cum_entry, editable=False)
            self.cumulative_vars.append(cum_var)

            inring_var = tk.StringVar(value="-")
            inring_entry = tk.Entry(
                table_frame, textvariable=inring_var, state="readonly",
                relief="flat", borderwidth=0, width=9,
            )
            inring_entry.grid(row=i + 1, column=3, sticky="w", padx=4, pady=2)
            self._install_context_menu(inring_entry, editable=False)
            self.inring_vars.append(inring_var)

            pop_var = tk.StringVar(value="-")
            pop_entry = tk.Entry(
                table_frame, textvariable=pop_var, width=10,
                font=("TkDefaultFont", 10, "bold"),
            )
            pop_entry.grid(row=i + 1, column=4, sticky="w", padx=4, pady=2)
            self._install_context_menu(pop_entry, editable=True)
            self.population_vars.append(pop_var)

        copy_row = ttk.Frame(table_frame)
        copy_row.grid(row=len(self.row_tokens) + 1, column=0, columnspan=5, sticky="w", padx=8, pady=(4, 6))
        self.copy_button = ttk.Button(
            copy_row,
            text="\u0e04\u0e31\u0e14\u0e25\u0e2d\u0e01\u0e40\u0e1b\u0e47\u0e19\u0e1f\u0e34\u0e25\u0e14\u0e4c JSON",
            command=self.on_copy_json,
        )
        self.copy_button.pack(side="left")
        self.copy_status_var = tk.StringVar(value="")
        ttk.Label(copy_row, textvariable=self.copy_status_var, foreground="#2ca02c").pack(
            side="left", padx=(8, 0)
        )

        log_frame = ttk.LabelFrame(right, text="\u0e2a\u0e16\u0e32\u0e19\u0e30\u0e01\u0e32\u0e23\u0e17\u0e33\u0e07\u0e32\u0e19 (\u0e40\u0e25\u0e37\u0e2d\u0e01/\u0e04\u0e31\u0e14\u0e25\u0e2d\u0e01\u0e44\u0e14\u0e49)")
        log_frame.pack(side="top", fill="both", expand=True, pady=(8, 0))
        self.log_text = tk.Text(log_frame, height=12, wrap="word", undo=False)
        self.log_text.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4)
        log_scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        log_scroll.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.bind("<Key>", self._block_text_edit)
        self.log_text.bind("<<Paste>>", lambda e: "break")
        self._install_context_menu(self.log_text, editable=False)

    # ------------------------------------------------- shared UI helpers --
    @staticmethod
    def _block_text_edit(event: tk.Event) -> str | None:
        ctrl_or_cmd = bool(event.state & 0x4)
        if ctrl_or_cmd and event.keysym.lower() in ("c", "a"):
            return None
        if event.keysym in (
            "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next",
            "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        ):
            return None
        return "break"

    def _install_context_menu(self, widget: tk.Widget, editable: bool) -> None:
        menu = tk.Menu(widget, tearoff=0)
        menu.add_command(label="\u0e04\u0e31\u0e14\u0e25\u0e2d\u0e01 (Copy)", command=lambda: self._copy_from(widget))
        if editable:
            menu.add_command(label="\u0e27\u0e32\u0e07 (Paste)", command=lambda: widget.event_generate("<<Paste>>"))
            menu.add_command(label="\u0e15\u0e31\u0e14 (Cut)", command=lambda: widget.event_generate("<<Cut>>"))
        menu.add_command(label="\u0e40\u0e25\u0e37\u0e2d\u0e01\u0e17\u0e31\u0e49\u0e07\u0e2b\u0e21\u0e14 (Select All)", command=lambda: self._select_all(widget))

        def show_menu(event: tk.Event) -> None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        widget.bind("<Button-3>", show_menu)

    def _copy_from(self, widget: tk.Widget) -> None:
        try:
            if isinstance(widget, tk.Text):
                text = widget.get("sel.first", "sel.last")
            else:
                text = widget.selection_get()
        except tk.TclError:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    @staticmethod
    def _select_all(widget: tk.Widget) -> None:
        if isinstance(widget, tk.Text):
            widget.tag_add("sel", "1.0", "end")
        elif isinstance(widget, (tk.Entry, ttk.Entry)):
            widget.selection_range(0, "end")

    def _append_log(self, text: str) -> None:
        for i, part in enumerate(text.split("\r")):
            if i > 0:
                self.log_text.delete("end-1c linestart", "end-1c")
            if part:
                self.log_text.insert("end", part)
        self.log_text.see("end")

    # -------------------------------------------------------- validation --
    def _validated_inputs(self) -> tuple[float, float, float] | None:
        try:
            lat = float(self.lat_var.get().strip())
            if not (-90 <= lat <= 90):
                raise ValueError
        except ValueError:
            self.status_var.set("\u0e25\u0e30\u0e15\u0e34\u0e08\u0e39\u0e14\u0e15\u0e49\u0e2d\u0e07\u0e40\u0e1b\u0e47\u0e19\u0e15\u0e31\u0e27\u0e40\u0e25\u0e02\u0e23\u0e30\u0e2b\u0e27\u0e48\u0e32\u0e07 -90 \u0e16\u0e36\u0e07 90")
            return None
        try:
            lon = float(self.lon_var.get().strip())
            if not (-180 <= lon <= 180):
                raise ValueError
        except ValueError:
            self.status_var.set("\u0e25\u0e2d\u0e07\u0e08\u0e34\u0e08\u0e39\u0e14\u0e15\u0e49\u0e2d\u0e07\u0e40\u0e1b\u0e47\u0e19\u0e15\u0e31\u0e27\u0e40\u0e25\u0e02\u0e23\u0e30\u0e2b\u0e27\u0e48\u0e32\u0e07 -180 \u0e16\u0e36\u0e07 180")
            return None
        try:
            ppb = float(self.people_per_building_var.get().strip())
            if ppb < 0:
                raise ValueError
        except ValueError:
            self.status_var.set("\u0e04\u0e19\u0e15\u0e48\u0e2d\u0e2b\u0e25\u0e31\u0e07\u0e15\u0e49\u0e2d\u0e07\u0e40\u0e1b\u0e47\u0e19\u0e15\u0e31\u0e27\u0e40\u0e25\u0e02\u0e21\u0e32\u0e01\u0e01\u0e27\u0e48\u0e32\u0e2b\u0e23\u0e37\u0e2d\u0e40\u0e17\u0e48\u0e32\u0e01\u0e31\u0e1a 0")
            return None
        return lat, lon, ppb

    # ------------------------------------------------------------ search --
    def on_search(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            return
        inputs = self._validated_inputs()
        if inputs is None:
            return
        lat, lon, ppb = inputs

        self._save_current_edits()  # keep any edits on the previous point

        self.run_button.configure(state="disabled")
        self.status_var.set("\u0e01\u0e33\u0e25\u0e31\u0e07\u0e04\u0e49\u0e19\u0e2b\u0e32...")
        self.copy_status_var.set("")
        for var in itertools.chain(self.cumulative_vars, self.inring_vars, self.population_vars):
            var.set("-")
        self.log_text.delete("1.0", "end")

        self.worker_thread = threading.Thread(
            target=self._worker, args=(lat, lon, ppb), daemon=True
        )
        self.worker_thread.start()

    def _worker(self, lat: float, lon: float, ppb: float) -> None:
        try:
            map_image = build_multi_ring_map_image(
                lat, lon, ALL_RADII_M, ALL_COLORS_HEX, DEFAULT_CACHE_DIR, self.current_layer
            )
            self.map_queue.put(("map", map_image))
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash the thread
            self.log_queue.put(f"[\u0e41\u0e1c\u0e19\u0e17\u0e35\u0e48] \u0e42\u0e2b\u0e25\u0e14\u0e41\u0e1c\u0e19\u0e17\u0e35\u0e48\u0e44\u0e21\u0e48\u0e2a\u0e33\u0e40\u0e23\u0e47\u0e08: {exc}\n")
            map_image = None

        old_stdout, old_stderr = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = QueueWriter(self.log_queue)
        try:
            ring_counts, extra_counts = run_rings_and_radii(
                lat, lon, NPL_RADII_M, (EXTRA_RADIUS_M,),
                DEFAULT_CACHE_DIR, DEFAULT_DATASET_LINKS_URL,
            )
            cumulative = list(itertools.accumulate(ring_counts))
            self.map_queue.put(
                ("done", (lat, lon, ppb, ring_counts, cumulative, extra_counts, map_image))
            )
        except Exception as exc:  # noqa: BLE001 - report it in the UI, don't crash the thread
            self.map_queue.put(("error", str(exc)))
        finally:
            sys.stdout, sys.stderr = old_stdout, old_stderr

    # --------------------------------------------------------- map layer --
    def on_layer_change(self, event: tk.Event | None = None) -> None:
        self.current_layer = self._layer_label_to_key.get(self.layer_var.get(), DEFAULT_LAYER)
        if self.current_key is None:
            return
        lat, lon = self.current_key
        threading.Thread(target=self._refresh_map_only, args=(lat, lon), daemon=True).start()

    def _refresh_map_only(self, lat: float, lon: float) -> None:
        try:
            map_image = build_multi_ring_map_image(
                lat, lon, ALL_RADII_M, ALL_COLORS_HEX, DEFAULT_CACHE_DIR, self.current_layer
            )
            self.map_queue.put(("map", map_image))
            if self.current_key in self.history:
                self.history[self.current_key]["map_image"] = map_image
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash the thread
            self.log_queue.put(f"[\u0e41\u0e1c\u0e19\u0e17\u0e35\u0e48] \u0e42\u0e2b\u0e25\u0e14\u0e41\u0e1c\u0e19\u0e17\u0e35\u0e48\u0e44\u0e21\u0e48\u0e2a\u0e33\u0e40\u0e23\u0e47\u0e08: {exc}\n")

    # --------------------------------------------------------------- JSON --
    @staticmethod
    def _clean_number(value: str) -> str:
        value = value.strip()
        return value if value not in ("", "-") else "0"

    def _var_for_token(self, token: str, var_list: list[tk.StringVar]) -> tk.StringVar:
        return var_list[self.row_tokens.index(token)]

    def on_copy_json(self) -> None:
        lines = [
            f'"{EXTRA_JSON_KEY}": "{self._clean_number(self._var_for_token("extra", self.population_vars).get())}"'
        ]
        for i, key in enumerate(NPL_JSON_KEYS):
            value = self._clean_number(self._var_for_token(f"ring{i}", self.population_vars).get())
            lines.append(f'"{key}": "{value}"')
        self.root.clipboard_clear()
        self.root.clipboard_append(",\n".join(lines))
        self.copy_status_var.set("\u0e04\u0e31\u0e14\u0e25\u0e2d\u0e01\u0e41\u0e25\u0e49\u0e27 \u2713")

    # ------------------------------------------------------------ history --
    def _save_current_edits(self) -> None:
        if self.current_key is None or self.current_key not in self.history:
            return
        self.history[self.current_key]["population"] = [v.get() for v in self.population_vars]

    def on_history_select(self, event: tk.Event | None = None) -> None:
        selection = self.history_list.curselection()
        if not selection:
            return
        self._save_current_edits()
        key = self.history_order[selection[0]]
        entry = self.history[key]

        self.lat_var.set(str(entry["lat"]))
        self.lon_var.set(str(entry["lon"]))
        self.people_per_building_var.set(str(entry["people_per_building"]))
        cum_display, inrow_display = display_rows(
            entry["ring_counts"], entry["cumulative"], entry["extra_counts"]
        )
        for i in range(len(self.row_tokens)):
            self.cumulative_vars[i].set(f"{cum_display[i]:,}")
            self.inring_vars[i].set(f"{inrow_display[i]:,}")
            self.population_vars[i].set(entry["population"][i])
        if entry.get("map_image") is not None:
            photo = ImageTk.PhotoImage(entry["map_image"])
            self.map_label.configure(image=photo)
            self.map_label.image = photo
        self.current_key = key
        self.status_var.set(f"\u0e41\u0e2a\u0e14\u0e07\u0e1c\u0e25\u0e40\u0e01\u0e48\u0e32: ({entry['lat']}, {entry['lon']})")

    # ----------------------------------------------------------- queues --
    def _drain_queues(self) -> None:
        try:
            while True:
                text = self.log_queue.get_nowait()
                self._append_log(text)
        except queue.Empty:
            pass

        try:
            while True:
                kind, payload = self.map_queue.get_nowait()
                if kind == "map":
                    photo = ImageTk.PhotoImage(payload)
                    self.map_label.configure(image=photo)
                    self.map_label.image = photo
                elif kind == "done":
                    lat, lon, ppb, ring_counts, cumulative, extra_counts, map_image = payload
                    cum_display, inrow_display = display_rows(ring_counts, cumulative, extra_counts)
                    population_display = [round(c * ppb) for c in inrow_display]
                    for i in range(len(self.row_tokens)):
                        self.cumulative_vars[i].set(f"{cum_display[i]:,}")
                        self.inring_vars[i].set(f"{inrow_display[i]:,}")
                        self.population_vars[i].set(str(population_display[i]))

                    key = history_key(lat, lon)
                    is_new = key not in self.history
                    self.history[key] = {
                        "lat": lat,
                        "lon": lon,
                        "people_per_building": ppb,
                        "ring_counts": ring_counts,
                        "cumulative": cumulative,
                        "extra_counts": extra_counts,
                        "population": [str(p) for p in population_display],
                        "map_image": map_image,
                    }
                    if is_new:
                        self.history_order.append(key)
                        self.history_list.insert("end", f"{lat}, {lon}")
                    else:
                        idx = self.history_order.index(key)
                        self.history_list.delete(idx)
                        self.history_list.insert(idx, f"{lat}, {lon}")
                    self.current_key = key
                    self.history_list.selection_clear(0, "end")
                    self.history_list.selection_set(self.history_order.index(key))

                    self.status_var.set("\u0e40\u0e2a\u0e23\u0e47\u0e08\u0e2a\u0e34\u0e49\u0e19")
                    self.run_button.configure(state="normal")
                elif kind == "error":
                    self.status_var.set(f"\u0e40\u0e01\u0e34\u0e14\u0e02\u0e49\u0e2d\u0e1c\u0e34\u0e14\u0e1e\u0e25\u0e32\u0e14: {payload}")
                    self.run_button.configure(state="normal")
        except queue.Empty:
            pass

        self.root.after(80, self._drain_queues)


def main() -> None:
    root = tk.Tk()
    NPLApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
