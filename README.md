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

## License

OpenStreetMap data is licensed under ODbL.
https://www.openstreetmap.org/copyright
