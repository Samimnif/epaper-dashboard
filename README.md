# E-Paper Home Dashboard

A Raspberry Pi–powered 7-colour e-ink display for home that shows the daily
info that actually matters:

* 🗑️ **Garbage collection day**: which bins go out this week (garbage, green,
  blue, black, yard trimmings)
* 🚌 **OC Transpo live bus arrivals**: next departures for your routes, with a
  small "how soon" gauge per route
* 🖼️ **Photo frame**: a rotating gallery photo fills the screen, with a big
  clock and a frosted-glass info panel drawn on top
* 🌐 **Web dashboard** on your LAN for uploading and deleting photos and checking
  bus/garbage status from your phone

> [!NOTE]
> Still a work in progress. Weather might come one day (maybe? I don't need it lol).

![Dashboard Layout](/img_doc/IMG_5402.jpeg)
![Raspberry PI Zero Connection](/img_doc/IMG_5403.jpeg)

## Hardware
* [Raspberry Pi Zero 2 W](https://www.raspberrypi.com/products/raspberry-pi-zero-2-w/)
* [7.3inch ACeP 7-Color E-Paper E-Ink Display Module, 800×480 Pixels (HAT F)](https://www.waveshare.com/7.3inch-e-Paper-HAT-F.htm)

## How it works

Everything runs as **one Python process** (`main.py`):

```
main.py (Flask, port 4000)
 ├─ bus-updater thread      → every 30s  → octranspo_gtfs.update_json()     ─► memory            ┐
 ├─ garbage-updater thread  → daily      → garbage_collection.get_garbage() ─► display-data.json ├─► data_store.py
 ├─ display-loop thread     → every 15m  → display_show.combined_disp()     ◄─ data_store.py     ┘
 └─ web UI                  → /  /upload  /delete  /gallery/<file>
```

* **Data refresh and panel refresh are decoupled.** Fetching bus and garbage
  data is cheap, so it runs often and keeps the web dashboard fresh. Redrawing
  the e-paper is slow and wears the panel, so it only repaints every 15
  minutes (about 96 redraws a day).
* **The photo advances every 4 redraws** (roughly hourly), cycling through
  `gallery/` in filename order.
* **Only one process touches the SPI bus**, so the hardware can't be driven by
  two things at once.
* **The panel sleeps between redraws**, as Waveshare recommends, and is
  re-initialised for each one.
* **Bus times stay in memory** so the SD card isn't written every 30 seconds.
  The feed is downloaded once per update, and a failed download keeps the last
  good times.
* **`data_store.py`** is the only way anything reads or writes
  `display-data.json`. Writes go to a temp file followed by an atomic
  `os.replace()`, a cross-process `filelock` guards each read-modify-write, and
  a missing or corrupt file is rebuilt with defaults instead of crashing.

### Files
| File | Purpose |
|---|---|
| `main.py` | Flask web UI, background updaters, and the e-paper display loop |
| `display_show.py` | Renders the combined view: full-bleed photo, clock, and frosted info panel |
| `formatting.py` | Formatting shared by the web UI and the e-paper, so both show the same thing |
| `octranspo_gtfs.py` | OC Transpo GTFS-realtime client (`ROUTE_STOPS` maps each route to its stop) |
| `garbage_collection.py` | Pulls the City of Ottawa collection calendar (ReCollect `.ics`) |
| `data_store.py` | Atomic, locked JSON storage, plus in-memory bus times |
| `epd7in3f.py`, `epdconfig.py` | Waveshare drivers for the 7.3" HAT (F) |
| `update.sh` | Pulls new commits and restarts the app (run from cron) |
| `bus_icons/` | Route badges (`<route>.bmp`) shown on the display |
| `gallery/` | Photos for the display (uploads are converted to 800×480 BMP) |
| `access_page.py` | Legacy standalone upload page, now merged into `main.py` and no longer needed |

## Setup

1. Set up your Raspberry Pi Zero with **Raspberry Pi OS Lite** and enable SPI
   (`sudo raspi-config` → Interface Options → SPI).
2. Install the system dependencies from the Waveshare
   [docs](https://www.waveshare.com/wiki/7.3inch_e-Paper_HAT_(F)_Manual#Working_With_Raspberry_Pi)
   for the 7.3 inch e-Paper HAT (F):
   ```bash
   sudo apt-get update
   sudo apt-get install python3-pip python3-pil python3-numpy python3-gpiozero
   sudo pip3 install RPi.GPIO spidev
   ```
   The drivers this project needs (`epd7in3f.py`, `epdconfig.py`) are already
   in the repo, so you don't need to clone Waveshare's repo unless you want
   their test scripts.
3. Clone this repo and install the Python dependencies:
   ```bash
   git clone <this repo> epaper-dashboard && cd epaper-dashboard
   pip3 install -r requirements.txt
   ```
4. **OC Transpo API key:** get one from the OC Transpo developer portal.
5. **Garbage schedule:** look up your address on the City of Ottawa collection
   calendar (powered by ReCollect) and copy your place ID.
6. Create a `.env` file in the project root (it's git-ignored):
   ```bash
   API_KEY="xxxxxxxxxxxxxxxxxxxxxxxxx"   # OC Transpo GTFS-RT subscription key
   CLIENT_ID="xxxxxxxx-xxxx-xxxx-xxxx"   # ReCollect place ID for your address
   FLASK_SECRET_KEY="something-random"   # optional
   ```
7. **OC Transpo static GTFS:** nothing to do. The app downloads `stops.txt`
   into `GTFSExport/` (git-ignored) at startup and checks for a new version
   once a day.
8. Make sure `Font.ttc` is in the project root.

## Running

```bash
python3 main.py
```

Then open `http://<pi-ip>:4000` to see the dashboard and manage photos.

To keep it running across reboots with **pm2**:

```bash
pm2 start main.py --name epaper-dashboard --interpreter python3
pm2 save
pm2 startup
```

### Automatic updates from git

`update.sh` pulls new commits for whichever branch is checked out, installs
changed Python dependencies, and restarts the pm2 app. It does nothing when
there is nothing new, and it won't overwrite local edits. To run it every night
at 4:17, run this once from the project folder:

```bash
(crontab -l 2>/dev/null; echo "17 4 * * * PATH=\"$PATH\" \"$PWD/update.sh\" >> \"$PWD/update.log\" 2>&1") | crontab -
```

Results are in `update.log`. If the app runs in a virtualenv, put
`PYTHON=/path/to/venv/bin/python` before the script's path.

> [!TIP]
> Upgrading from the old two-process setup? Run `pm2 delete` on the old
> `main` and `access_page` processes first. Everything now lives in `main.py`.

## Customizing

| What | Where |
|---|---|
| Bus routes and stops | `ROUTE_STOPS` in `octranspo_gtfs.py` (the single source of truth; its order is the display order), plus a `bus_icons/<route>.bmp` |
| Panel repaint interval | `COMBINED_REFRESH_INTERVAL` in `main.py` (shorter = snappier but more wear) |
| How often the photo changes | `PHOTOS_PER_ROTATION` in `main.py` |
| Bus/garbage/stop data fetch cadence | `BUS_UPDATE_INTERVAL`, `GARBAGE_UPDATE_INTERVAL`, `GTFS_UPDATE_INTERVAL` in `main.py` |
| Clock and info panel position | `TIME_CORNER`, `INFO_CORNER` in `display_show.py` |
| Frosted panel look | `PANEL_*` constants in `display_show.py` (size, blur, tint, opacity) |

The data modules can also be run on their own to test them, for example
`python3 octranspo_gtfs.py` or `python3 garbage_collection.py`.
