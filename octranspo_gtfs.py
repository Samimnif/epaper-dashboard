import csv
import io
import os
import shutil
import tempfile
import urllib.request
import zipfile

from dotenv import load_dotenv
from google.transit import gtfs_realtime_pb2

from data_store import read_data, set_live_data

load_dotenv()

API_KEY = os.getenv('API_KEY')

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STOPS_PATH = os.path.join(_BASE_DIR, "GTFSExport", "stops.txt")
STATIC_GTFS_URL = "https://oct-gtfs-emasagcnfmcgeham.z01.azurefd.net/public-access/GTFSExport.zip"
_stop_codes = {}  # stop_id -> stop_code

# route -> stop_code, kept in one place so it's easy to add/remove routes
ROUTE_STOPS = {
    '99': '4645',
    '73': '9819',
    '74': '9819',
    '70': '9819',
    '110': '9819',
    '198': '9819',
    '299': '4645',
    '283': '9819',
}


def _parse_stops(text):
    """stops.txt contents -> {stop_id: stop_code}."""
    return {row['stop_id']: row.get('stop_code') for row in csv.DictReader(io.StringIO(text))}


def _load_static_gtfs():
    global _stop_codes
    try:
        with open(STOPS_PATH, newline='', encoding='utf-8-sig') as file:
            _stop_codes = _parse_stops(file.read())
    except FileNotFoundError:
        print("octranspo_gtfs: no stops.txt yet, it will be downloaded")


def refresh_static_gtfs():
    """Download OC Transpo's current schedule export and switch to its stops.txt.

    Takes effect immediately, no restart needed. The existing file is kept if
    the download fails or the new one contains none of our stops.
    """
    global _stop_codes
    with tempfile.TemporaryFile() as archive:
        with urllib.request.urlopen(STATIC_GTFS_URL, timeout=60) as response:
            shutil.copyfileobj(response, archive)
        with zipfile.ZipFile(archive) as z:
            raw = z.read("stops.txt")

    try:
        with open(STOPS_PATH, "rb") as file:
            if file.read() == raw:
                print("octranspo_gtfs: static GTFS already up to date")
                return
    except FileNotFoundError:
        pass

    stop_codes = _parse_stops(raw.decode('utf-8-sig'))
    wanted = set(ROUTE_STOPS.values())
    missing = wanted - set(stop_codes.values())
    if missing == wanted:
        raise ValueError("new stops.txt has none of our stops, keeping the old one")
    if missing:
        print(f"octranspo_gtfs: warning, stops {sorted(missing)} are no longer in the GTFS data")

    os.makedirs(os.path.dirname(STOPS_PATH), exist_ok=True)
    tmp_path = STOPS_PATH + ".tmp"
    with open(tmp_path, "wb") as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp_path, STOPS_PATH)
    _stop_codes = stop_codes
    print("octranspo_gtfs: static GTFS updated")


_load_static_gtfs()


def get_trips():
    try:
        url = "https://nextrip-public-api.azure-api.net/octranspo/gtfs-rt-tp/beta/v1/TripUpdates"
        hdr = {
            'Cache-Control': 'no-cache',
            'Ocp-Apim-Subscription-Key': API_KEY,
        }
        req = urllib.request.Request(url, headers=hdr, method='GET')
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.read()
    except Exception as e:
        print(f"octranspo_gtfs: failed to fetch trip updates: {e}")
        return None


def get_bus_times(data):
    """Parse one TripUpdates feed into {route: sorted arrival timestamps} for ROUTE_STOPS."""
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(data)

    times = {route: [] for route in ROUTE_STOPS}
    for entity in feed.entity:
        if not entity.HasField("trip_update"):
            continue

        trip_update = entity.trip_update
        route = trip_update.trip.route_id
        if route not in ROUTE_STOPS:
            continue

        for stu in trip_update.stop_time_update:
            if _stop_codes.get(stu.stop_id) != ROUTE_STOPS[route]:
                continue

            if stu.HasField("arrival"):
                times[route].append(stu.arrival.time)
            elif stu.HasField("departure"):
                times[route].append(stu.departure.time)

    for route_times in times.values():
        route_times.sort()
    return times


def update_json():
    """Fetch the live feed once and publish times for every configured route.

    If the download or parse fails, the last good times are left alone (ones
    that have already passed are filtered out when they are displayed).
    """
    data = get_trips()
    if data is None:
        return

    set_live_data(get_bus_times(data))
    print("octranspo_gtfs: bus times updated")


if __name__ == "__main__":
    if not _stop_codes:
        refresh_static_gtfs()
    update_json()
    data = read_data()
    for route in ROUTE_STOPS:
        print(route, data.get(route, []))
