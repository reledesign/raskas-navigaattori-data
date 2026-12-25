# Raskas Navigaattori Data

Parking, rest area and service area datasets for Finland.

This repository contains public map data only.
The navigation application's source code is maintained separately.

## Contents

- `build_parking_release.py` builds the OSM parking dataset from a
  Geofabrik Finland PBF extract.
- `merge_parking_data.py` merges Tievelho rest area/service area features
  and manually verified observations into the OSM dataset, then regenerates
  `parking_manifest.json` from the final merged file.
- `tievelho_palvelualueet.json` is the Tievelho source dataset.
- `parking_verified_fi.json` contains manual verification observations.
- `.github/workflows/update_parking_database.yml` runs the monthly build and
  publishes `parking_fi.json` and `parking_manifest.json` as a GitHub release.

## Data sources

- OpenStreetMap contributors
- Geofabrik Finland
- Tievelho palvelualueet

The Tievelho-derived entries are candidates unless separately verified.
Suitability for heavy vehicles must always be checked on site.

## Heavy-vehicle candidate rules

- OSM `rest_area`, `services` and `truck_parking` items are heavy candidates.
- OSM parking items with explicit HGV access are heavy candidates.
- Open OSM `parking=layby` items and open parking items with a positive
  numeric `capacity:hgv` are heavy candidates.
- Tievelho `Pysäköimisalue` items on main roads (road numbers 1-99) are
  heavy candidates and are marked as unreviewed unless separately verified.
- Explicit `hgv=no`/`private` or `access=no`/`private` prevents the
  automatic heavy-candidate classification.
- For the inferred OSM `layby` and `capacity:hgv` rules, restricted public
  access (`customers`, `permit`) also prevents classification.

## License

OpenStreetMap data is licensed under ODbL.
https://www.openstreetmap.org/copyright
