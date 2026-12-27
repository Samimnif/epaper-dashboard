import urllib.request
import os
import csv

from dotenv import load_dotenv
from google.transit import gtfs_realtime_pb2

from data_store import read_data, set_live_data

load_dotenv()

API_KEY = os.getenv('API_KEY')

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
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


def _load_static_gtfs():
    stops_path = os.path.join(_BASE_DIR, "GTFSExport", "stops.txt")
    with open(stops_path, mode='r', newline='', encoding='utf-8') as file:
        for row in csv.DictReader(file):
            _stop_codes[row['stop_id']] = row.get('stop_code')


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
    update_json()
    data = read_data()
    for route in ROUTE_STOPS:
        print(route, data.get(route, []))
