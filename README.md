# Raskas Navigaattori Data

Parking, rest area and service area datasets for Finland.

This repository contains public map data only.
The navigation application's source code is maintained separately.

## Contents

- `build_parking_release.py` builds the OSM parking dataset from a
  Geofabrik Finland PBF extract.
- `merge_parking_data.py` merges Tievelho rest area/service area features,
  manually verified observations, community feedback and admin overrides into
  the OSM dataset, then regenerates `parking_manifest.json` from the final
  merged file.
- `tievelho_palvelualueet.json` is the Tievelho source dataset.
- `parking_verified_fi.json` contains manual verification observations.
- `parking_admin_overrides.json` (optional) contains maintainer overrides that
  take precedence over manual verification and community votes.
- `feedback-worker/` contains the Cloudflare Worker and D1 schema for anonymous
  community votes. See `feedback-worker/README.md`.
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

## Community feedback and admin overrides

The merge script accepts two optional inputs:

- `--community-votes parking_community_votes.json`

  ```json
  {
    "schemaVersion": 1,
    "generatedAt": "2027-01-01T03:00:00Z",
    "items": [
      { "id": "osm_node_10248420564", "yes": 4, "no": 1 }
    ]
  }
  ```

  Each item with votes gets `communityVotes` and `communityStatus`:
  - `supported`: at least 3 yes votes and at least 75 % yes
  - `rejected`: at least 3 no votes and at least 75 % no
  - `mixed`: votes exist but neither threshold is met

  Unless `heavyVerified` is set manually, `supported` sets
  `heavyCandidate: true` and `rejected` sets `heavyCandidate: false`.
  The workflow downloads this file from the Worker's
  `/v1/votes/summary` endpoint when the `PARKING_FEEDBACK_URL` repository
  variable is set. If the fetch fails, the release continues without
  community votes.

- `--admin-overrides parking_admin_overrides.json`

  ```json
  {
    "schemaVersion": 1,
    "items": [
      {
        "id": "osm_node_10248420564",
        "heavyCandidate": true,
        "communityStatus": "supported",
        "note": "Tarkistettu tien päällä 1/2027"
      }
    ]
  }
  ```

  Admin overrides are applied last and take precedence over manual
  verification, community votes and automatic rules. An override can target
  an exact `osm_...` or `tievelho:...` item id, or a raw Tievelho OID (which
  matches both the Tievelho item and any OSM item linked to it). The applied
  fields are copied to the item as `adminOverride`.

## License

OpenStreetMap data is licensed under ODbL.
https://www.openstreetmap.org/copyright
