"""Build OSM parking JSON and release manifest from Finland PBF.
Requires: pip install osmium
Usage: python build_parking_release.py finland-latest.osm.pbf v2026.12.20
"""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import osmium

FIELDS = ('name', 'name:fi', 'hgv', 'access', 'capacity', 'capacity:hgv', 'parking', 'fee', 'maxstay', 'operator', 'surface')
RESTRICTED_ACCESS = ('no', 'private', 'customers', 'permit')


def kind(t):
    if t.get('highway') == 'rest_area': return 'rest_area'
    if t.get('highway') == 'services': return 'services'
    if t.get('amenity') == 'truck_parking': return 'truck_parking'
    if t.get('amenity') == 'parking': return 'parking'
    return None


def heavy(k, t):
    access = t.get('access')
    if t.get('hgv') in ('no', 'private') or access in ('no', 'private'):
        return False
    if t.get('hgv') in ('yes', 'designated', 'official', 'permissive') or k in ('rest_area', 'services', 'truck_parking'):
        return True
    if access in RESTRICTED_ACCESS:
        return False
    if t.get('parking') == 'layby':
        return True
    capacity_hgv = str(t.get('capacity:hgv', '')).strip()
    return capacity_hgv.isdigit() and int(capacity_hgv) > 0


class Handler(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.items = []
        self.skipped = 0

    def add(self, obj, prefix, lat, lon):
        t = dict(obj.tags)
        k = kind(t)
        if k is None: return
        row = {'id': f'osm_{prefix}_{obj.id}', 'lat': round(lat, 7), 'lon': round(lon, 7),
               'kind': k, 'heavyCandidate': heavy(k, t)}
        for field in FIELDS:
            if field in t: row[field] = t[field]
        self.items.append(row)

    def node(self, n):
        if kind(n.tags) is None: return
        if n.location.valid(): self.add(n, 'node', n.location.lat, n.location.lon)
        else: self.skipped += 1

    def way(self, w):
        if kind(w.tags) is None: return
        pts = [(n.location.lat, n.location.lon) for n in w.nodes if n.location.valid()]
        if pts:
            self.add(w, 'way', sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        else: self.skipped += 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('pbf', type=Path)
    parser.add_argument('tag')
    args = parser.parse_args()
    if not args.pbf.is_file(): parser.error('PBF file not found')
    if not args.tag.startswith('v') or not all(c.isalnum() or c in '.-' for c in args.tag):
        parser.error('Invalid release tag')
    handler = Handler()
    handler.apply_file(str(args.pbf), locations=True, idx='flex_mem')
    handler.items.sort(key=lambda r: r['id'])
    if len(handler.items) < 10000:
        raise SystemExit(f'Unexpectedly small dataset: {len(handler.items)}; refusing to publish')
    data = {'schemaVersion': 1, 'source': 'OpenStreetMap / Geofabrik Finland',
            'generatedAt': datetime.now(timezone.utc).isoformat(),
            'coverage': 'Finland extract, OSM nodes and ways only', 'items': handler.items}
    path = Path('parking_fi.json')
    with path.open('w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {'schemaVersion': 1,
                'url': f'https://github.com/reledesign/raskas-navigaattori-data/releases/download/{args.tag}/parking_fi.json',
                'sha256': digest, 'itemCount': len(handler.items)}
    Path('parking_manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(f'Built {len(handler.items)} objects; {path.stat().st_size} bytes; skipped {handler.skipped}; SHA256 {digest}')


if __name__ == '__main__':
    main()
