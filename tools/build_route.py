"""Build route.json: the driving route drawn on the guide's maps, from the public OSRM router.

  python tools/build_route.py

Edit LEGS when the plan changes (stops are (lon, lat)). Each leg's km/hours are stored
for the drive-time labels on the top map.
"""
import json
import pathlib

import requests  # stdlib urllib rejects the OSRM demo server's certificate chain on some machines

OUT = pathlib.Path(__file__).resolve().parent.parent / "route.json"
LOUISVILLE, ANN_ARBOR, TORONTO = (-85.76, 38.25), (-83.74, 42.28), (-79.38, 43.65)
OTTAWA, MONTREAL = (-75.70, 45.42), (-73.57, 45.50)
DOMAINE_ENCHANTEUR, MONT_GOSFORD = (-72.93, 46.58), (-70.87, 45.31)
LEGS = {
    "main": [LOUISVILLE, ANN_ARBOR, TORONTO, MONTREAL],   # drive up
    "back": [MONTREAL, OTTAWA, TORONTO],                  # drive back via Ottawa
    "skate": [MONTREAL, DOMAINE_ENCHANTEUR],              # day trips
    "gosford": [MONTREAL, MONT_GOSFORD],
}


def route(points):
    url = ("https://router.project-osrm.org/route/v1/driving/"
           + ";".join(f"{x},{y}" for x, y in points) + "?overview=simplified&geometries=geojson")
    r = requests.get(url, headers={"User-Agent": "trip-guide-route-builder"}, timeout=120)
    r.raise_for_status()
    return r.json()["routes"][0]


def main():
    feats = []
    for leg, points in LEGS.items():
        r = route(points)
        legs = [{"km": round(l["distance"] / 1000), "h": round(l["duration"] / 3600, 1)} for l in r["legs"]]
        coords = [[round(x, 4), round(y, 4)] for x, y in r["geometry"]["coordinates"]]
        feats.append({"type": "Feature", "properties": {"leg": leg, "legs": legs},
                      "geometry": {"type": "LineString", "coordinates": coords}})
        print(leg, legs)
    OUT.write_text(json.dumps({"type": "FeatureCollection", "features": feats}, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {OUT.name} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
