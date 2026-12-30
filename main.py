#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Single-process e-paper dashboard.

Display behaviour:
  - The panel always shows combined_disp(): a full-bleed gallery photo with
    bus/garbage info overlaid in a corner box (see display_show.py).
  - Since this panel only supports full-screen refreshes (no partial
    refresh), showing the photo and the info together costs nothing extra
    per redraw versus showing either alone - it's just one draw call.
  - The whole combined view redraws every COMBINED_REFRESH_INTERVAL. The
    photo itself only advances to the next one every PHOTOS_PER_ROTATION
    redraws, so it doesn't need its own separate timer.

Refresh cadence reasoning:
  - Data keeps refreshing in the background every 30s (bus) / daily
    (garbage) regardless - that's cheap (one HTTP call each) and
    keeps the web dashboard fresh, since it reads the data store on
    every page load. Bus times stay in memory to spare the SD card.
  - The physical e-paper redraw is the expensive, wear-inducing part, so
    it's throttled independently. At the default 15-minute interval this
    is ~96 redraws/day - fewer than the old split schedule (~134/day) even
    though it now shows more information at once.
  - Garbage data barely changes (once a day) and a wall display doesn't
    need to be accurate to the minute on bus ETAs, so 15 minutes is a
    reasonable default. Tune COMBINED_REFRESH_INTERVAL if you want it
    snappier (more wear) or even more conservative (less wear).
"""

import os
import time
import threading
from datetime import datetime

from flask import (
    Flask, request, redirect, url_for,
    send_from_directory, render_template_string, flash
)
from werkzeug.utils import secure_filename
from PIL import Image

from data_store import read_data, last_updated
from formatting import format_collection_date, active_bins, format_bus_times
from garbage_collection import get_garbage
from octranspo_gtfs import update_json, refresh_static_gtfs, ROUTE_STOPS
from display_show import edisplay

APP_DIR = os.path.dirname(os.path.abspath(__file__))
GALLERY_DIR = os.path.join(APP_DIR, "gallery")
os.makedirs(GALLERY_DIR, exist_ok=True)

TARGET_SIZE = (800, 480)
ALLOWED_EXT = {"png", "jpg", "jpeg", "webp", "bmp", "gif", "tiff"}

# Background data fetch cadence (cheap: just an HTTP call)
BUS_UPDATE_INTERVAL = 30          # seconds
GARBAGE_UPDATE_INTERVAL = 86400   # seconds (once a day)
GTFS_UPDATE_INTERVAL = 86400      # seconds (once a day)
DAILY_RETRY_INTERVAL = 300        # seconds until a failed daily update is tried again

# Physical e-paper redraw cadence (expensive: a real panel refresh).
# Decoupled from the data fetch above on purpose - see module docstring.
COMBINED_REFRESH_INTERVAL = 900    # 15 minutes - how often the panel repaints
PHOTOS_PER_ROTATION = 4            # advance to the next photo every N redraws (~hourly at 15 min)
LOOP_POLL_INTERVAL = 30            # how often we just *check* if it's time to redraw
FIRST_BUS_FETCH_TIMEOUT = 30       # max seconds the first redraw waits for bus times

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "change-me")

display = edisplay()
_gallery_index = 0
_redraw_count = 0
_gallery_index_lock = threading.Lock()
stop_event = threading.Event()
_first_bus_fetch_done = threading.Event()


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------

def _repeat(interval, func, name, retry_interval=None):
    """Run func() once immediately, then every `interval` seconds, until stop_event fires.

    If func() raises, the next try comes after `retry_interval` seconds instead (when given).
    """
    def worker():
        while not stop_event.is_set():
            delay = interval
            try:
                func()
            except Exception as e:
                print(f"[{name}] error: {e}")
                if retry_interval is not None:
                    delay = retry_interval
            stop_event.wait(delay)

    t = threading.Thread(target=worker, name=name, daemon=True)
    t.start()
    return t


def _update_buses():
    try:
        update_json()
    finally:
        _first_bus_fetch_done.set()


def _display_loop():
    """Redraws the combined photo+info view on a slow, fixed cadence.

    Data (bus times, garbage schedule) keeps refreshing in the background
    on its own faster cadence - only the physical panel redraw is throttled
    here, to manage e-paper wear.
    """
    global _gallery_index, _redraw_count
    last_refresh = 0.0

    # Bus times aren't saved to disk, so without this the first redraw could
    # show "No buses soon" for a full refresh interval after every restart.
    _first_bus_fetch_done.wait(FIRST_BUS_FETCH_TIMEOUT)

    while not stop_event.is_set():
        now_ts = time.time()
        if now_ts - last_refresh >= COMBINED_REFRESH_INTERVAL:
            try:
                files = [
                    os.path.join(GALLERY_DIR, f)
                    for f in sorted(os.listdir(GALLERY_DIR))
                    if os.path.isfile(os.path.join(GALLERY_DIR, f))
                ]
                path = None
                if files:
                    with _gallery_index_lock:
                        if _gallery_index >= len(files):
                            _gallery_index = 0
                        path = files[_gallery_index]

                        _redraw_count += 1
                        if _redraw_count >= PHOTOS_PER_ROTATION:
                            _redraw_count = 0
                            _gallery_index += 1

                display.combined_disp(path)
            except Exception as e:
                print(f"[display-loop] error: {e}")

            last_refresh = now_ts

        stop_event.wait(LOOP_POLL_INTERVAL)


def start_background_workers():
    _repeat(BUS_UPDATE_INTERVAL, _update_buses, "bus-updater")
    _repeat(GARBAGE_UPDATE_INTERVAL, get_garbage, "garbage-updater", DAILY_RETRY_INTERVAL)
    _repeat(GTFS_UPDATE_INTERVAL, refresh_static_gtfs, "gtfs-updater", DAILY_RETRY_INTERVAL)
    threading.Thread(target=_display_loop, name="display-loop", daemon=True).start()


# ---------------------------------------------------------------------------
# Image handling (from the old access_page.py)
# ---------------------------------------------------------------------------

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def convert_to_800x480_bmp(img: Image.Image) -> Image.Image:
    """Resize preserving aspect ratio then center-crop to 800x480."""
    img = img.convert("RGB")
    img_ratio = img.width / img.height
    target_ratio = TARGET_SIZE[0] / TARGET_SIZE[1]

    if img_ratio > target_ratio:
        new_h = TARGET_SIZE[1]
        new_w = int(new_h * img_ratio)
    else:
        new_w = TARGET_SIZE[0]
        new_h = int(new_w / img_ratio)

    img = img.resize((new_w, new_h), Image.LANCZOS)

    left = (img.width - TARGET_SIZE[0]) // 2
    top = (img.height - TARGET_SIZE[1]) // 2
    return img.crop((left, top, left + TARGET_SIZE[0], top + TARGET_SIZE[1]))


def list_gallery_files():
    files = []
    for name in sorted(os.listdir(GALLERY_DIR)):
        full = os.path.join(GALLERY_DIR, name)
        if not os.path.isfile(full):
            continue
        st = os.stat(full)
        files.append({
            "name": name,
            "full_path": os.path.abspath(full),
            "size_kb": round(st.st_size / 1024, 1),
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "url": url_for("gallery_file", filename=name),
        })
    return files


# ---------------------------------------------------------------------------
# Dashboard template - gallery upload/manage + live bus & garbage status
# ---------------------------------------------------------------------------

PAGE = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>E-Paper Dashboard</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
  <style>
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace; }
    .path { max-width: 420px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bus-time { display: inline-block; margin: 2px 6px 2px 0; }
  </style>
</head>

<body class="bg-light">
<div class="container py-4">

  <div class="d-flex justify-content-between align-items-center mb-3">
    <h3 class="mb-0">E-Paper Dashboard</h3>
    <a class="btn btn-outline-secondary btn-sm" href="/">Refresh</a>
  </div>

  {% with messages = get_flashed_messages() %}
    {% if messages %}
      {% for m in messages %}
        <div class="alert alert-warning py-2">{{ m }}</div>
      {% endfor %}
    {% endif %}
  {% endwith %}

  {% if data_updated %}
    <p class="text-muted small mb-3">Data last refreshed: {{ data_updated }}</p>
  {% endif %}

  <div class="row g-3 mb-4">
    <div class="col-md-6">
      <div class="card shadow-sm h-100">
        <div class="card-header"><strong>Garbage / Recycling</strong></div>
        <div class="card-body">
          <p class="mb-2">Collection date: <strong>{{ collection_date }}</strong></p>
          {% if bins_this_week %}
            {% for b in bins_this_week %}
              <span class="badge {{ b.badge_class }} me-1">{{ b.label }}</span>
            {% endfor %}
          {% else %}
            <p class="text-muted mb-0">No collection scheduled this week.</p>
          {% endif %}
        </div>
      </div>
    </div>

    <div class="col-md-6">
      <div class="card shadow-sm h-100">
        <div class="card-header"><strong>Next Buses</strong></div>
        <div class="card-body">
          <table class="table table-sm mb-0">
            <thead><tr><th>Route</th><th>Next arrivals</th></tr></thead>
            <tbody>
              {% for route, entries in bus_rows.items() %}
                <tr>
                  <td class="mono">{{ route }}</td>
                  <td>
                    {% if entries %}
                      {% for e in entries %}
                        <span class="badge text-bg-light border bus-time">
                          {{ e.clock }} <span class="text-muted">({{ e.minutes }} min)</span>
                        </span>
                      {% endfor %}
                    {% else %}
                      <span class="text-muted">No upcoming times</span>
                    {% endif %}
                  </td>
                </tr>
              {% endfor %}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>

  <div class="card shadow-sm mb-4">
    <div class="card-body">
      <form method="POST" action="/upload" enctype="multipart/form-data" class="row g-3">
        <div class="col-md-8">
          <label class="form-label">Upload an image for the gallery rotation</label>
          <input class="form-control" type="file" name="image" accept="image/*" required>
          <div class="form-text">We resize + center-crop to 800×480, then save as BMP.</div>
        </div>
        <div class="col-md-4 d-flex align-items-end">
          <button class="btn btn-primary w-100" type="submit">Upload & Convert</button>
        </div>
      </form>
    </div>
  </div>

  <div class="card shadow-sm">
    <div class="card-header d-flex justify-content-between align-items-center">
      <div><strong>Gallery</strong> <span class="text-muted">({{ files|length }} files)</span></div>
    </div>

    <div class="table-responsive">
      <table class="table table-striped table-hover align-middle mb-0">
        <thead class="table-light">
          <tr>
            <th>Image</th>
            <th>File</th>
            <th style="width: 110px;">Size</th>
            <th style="width: 190px;">Modified</th>
            <th style="width: 180px;" class="text-end">Actions</th>
          </tr>
        </thead>
        <tbody>
          {% for f in files %}
            <tr>
              <td><img src="{{ f.url }}" style="height:70px"></td>
              <td class="path"><a class="mono" href="{{ f.url }}">{{ f.name }}</a></td>
              <td class="mono">{{ f.size_kb }} KB</td>
              <td class="mono">{{ f.mtime }}</td>
              <td class="text-end">
                <a class="btn btn-sm btn-outline-success" href="{{ f.url }}">View</a>
                <form method="POST" action="/delete" class="d-inline"
                      onsubmit="return confirm('Delete {{ f.name }}?');">
                  <input type="hidden" name="filename" value="{{ f.name }}">
                  <button class="btn btn-sm btn-outline-danger">Delete</button>
                </form>
              </td>
            </tr>
          {% endfor %}
          {% if files|length == 0 %}
            <tr><td colspan="5" class="text-center text-muted py-4">No files yet.</td></tr>
          {% endif %}
        </tbody>
      </table>
    </div>
  </div>

</div>
</body>
</html>
"""


@app.get("/")
def index():
    data = read_data()
    updated = last_updated()
    return render_template_string(
        PAGE,
        files=list_gallery_files(),
        collection_date=format_collection_date(data.get("date")),
        bins_this_week=active_bins(data),
        bus_rows={route: format_bus_times(data.get(route, [])) for route in ROUTE_STOPS},
        data_updated=updated.strftime("%Y-%m-%d %H:%M:%S") if updated else None,
    )


@app.post("/upload")
def upload():
    file = request.files.get("image")
    if not file or file.filename == "":
        flash("No file selected.")
        return redirect(url_for("index"))

    if not allowed_file(file.filename):
        flash("Unsupported file type.")
        return redirect(url_for("index"))

    safe = secure_filename(file.filename)
    base = os.path.splitext(safe)[0]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_name = f"{base}_{stamp}_800x480.bmp"
    out_path = os.path.join(GALLERY_DIR, out_name)

    try:
        img = Image.open(file.stream)
        bmp = convert_to_800x480_bmp(img)
        bmp.save(out_path, format="BMP")
    except Exception as e:
        flash(f"Conversion failed: {e}")
        return redirect(url_for("index"))

    flash(f"Saved {out_name}")
    return redirect(url_for("index"))


@app.post("/delete")
def delete_file():
    name = os.path.basename(request.form.get("filename", ""))
    if not name:
        return redirect(url_for("index"))

    path = os.path.join(GALLERY_DIR, name)
    if os.path.isfile(path):
        os.remove(path)
        flash(f"Deleted {name}")
    else:
        flash("File not found.")

    return redirect(url_for("index"))


@app.get("/gallery/<path:filename>")
def gallery_file(filename):
    return send_from_directory(GALLERY_DIR, os.path.basename(filename), as_attachment=False)


if __name__ == "__main__":
    start_background_workers()
    # debug=False and use_reloader=False are important here: Flask's reloader
    # spawns a SECOND process, which would mean two processes fighting over
    # the same SPI/e-paper hardware and background threads running twice.
    app.run(host="0.0.0.0", port=4000, debug=False, use_reloader=False)