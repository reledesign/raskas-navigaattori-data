"""Merge Tievelho rest area/parking features into the OSM parking database.

The input OSM JSON is produced by build_parking_release.py from the Finland PBF.
Tievelho features are matched to OSM items by OID, distance or normalized name.
Matched OSM items are enriched with Tievelho names, kind and verification data.
Unmatched Tievelho features are appended as Tievelho candidates.

The output is written atomically and parking_manifest.json is regenerated from
the final merged file, so sha256 and itemCount always describe the release file.

Usage (in the data repository root, after build_parking_release.py):
    python merge_parking_data.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

EARTH_RADIUS_M = 6371000.0
MATCH_DISTANCE_M = 120.0
NAME_MATCH_DISTANCE_M = 450.0
INCLUDE_OTHER_AREAS = False

GRID_CELL_DEG = 0.05
# Conservative lower bound for one grid cell at Finland's highest latitude.
# Used to stop nearest-neighbour search once no outside cell can be closer.
OUTSIDE_MIN_KM_PER_RING = GRID_CELL_DEG * 111.32 * 0.333

HEAVY_KINDS = frozenset({"rest_area", "services", "truck_parking"})
KIND_PRIORITY = {"parking": 0, "truck_parking": 1, "services": 2, "rest_area": 2}
TIEVELHO_KINDS = {
    "Levähdysalue": "rest_area",
    "Yksityinen palvelualue": "services",
    "Palvelualue": "services",
}
MAIN_ROAD_MAX = 99
TIEVELHO_PARKING_TYPE = "Pysäköimisalue"
COMMUNITY_MIN_DEVICES = 3
COMMUNITY_APPROVAL_RATIO = 0.75
COMMUNITY_STATUSES = ("supported", "rejected", "mixed")
DEFAULT_COMMUNITY_VOTES = Path("parking_community_votes.json")
DEFAULT_ADMIN_OVERRIDES = Path("parking_admin_overrides.json")

GENERIC_NAME_RE = re.compile(
    r"\b(?:erillinen|p-alue|pysäköinti(?:alue)?|pysäköimisalue|levähdysalue|th|i+)\b"
)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (
        math.sin(dp / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    )
    a = min(1.0, max(0.0, a))
    return 2.0 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def normalize_name(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    s = value.casefold()
    s = GENERIC_NAME_RE.sub(" ", s)
    return re.sub(r"[^0-9a-zåäö]+", "", s)


def item_name(item: dict) -> str | None:
    for key in ("name:fi", "name"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def map_kind(raw_type: object) -> str:
    if isinstance(raw_type, str):
        return TIEVELHO_KINDS.get(raw_type, "parking")
    return "parking"


def tievelho_road_number(record: dict) -> int | None:
    value = (record.get("props") or {}).get("sijainti_tie")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def first_tievelho_string(records: list[dict], key: str) -> str | None:
    for record in records:
        value = (record.get("props") or {}).get(key)
        if isinstance(value, str) and value:
            return value
    return None


def is_main_road_parking(record: dict) -> bool:
    if record.get("raw_type") != TIEVELHO_PARKING_TYPE:
        return False
    road = tievelho_road_number(record)
    return road is not None and 1 <= road <= MAIN_ROAD_MAX


def load_json(path: Path) -> object:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_osm(path: Path) -> tuple[dict, list[dict]]:
    data = load_json(path)
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ValueError(f"{path}: unsupported OSM data schema")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError(f"{path}: OSM items missing or empty")

    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError(f"{path}: invalid OSM item")
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            raise ValueError(f"{path}: OSM item without valid id")
        if item_id.startswith("tievelho:"):
            raise ValueError(
                f"{path}: input already contains merged Tievelho items; "
                "use the pure OSM output from build_parking_release.py"
            )
        if item_id in seen:
            raise ValueError(f"{path}: duplicate OSM id {item_id}")
        seen.add(item_id)
        lat, lon = item.get("lat"), item.get("lon")
        if (
            isinstance(lat, bool)
            or isinstance(lon, bool)
            or not isinstance(lat, (int, float))
            or not isinstance(lon, (int, float))
            or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0)
        ):
            raise ValueError(f"{path}: invalid coordinates for {item_id}")
        if "externalRefs" in item and item["externalRefs"]:
            raise ValueError(
                f"{path}: input already contains externalRefs; "
                "use the pure OSM output from build_parking_release.py"
            )
    return data, items


def load_tievelho(path: Path) -> list[dict]:
    data = load_json(path)
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise ValueError(f"{path}: invalid Tievelho GeoJSON")
    features = data.get("features")
    if not isinstance(features, list):
        raise ValueError(f"{path}: Tievelho features missing")
    return features


def load_verified(path: Path) -> dict[str, dict]:
    if not path.exists():
        print(f"Verification file not found, continuing without it: {path}")
        return {}
    data = load_json(path)
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ValueError(f"{path}: unsupported verification schema")
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError(f"{path}: verification items missing")
    verified: dict[str, dict] = {}
    for row in items:
        if not isinstance(row, dict):
            raise ValueError(f"{path}: invalid verification row")
        source_id = row.get("sourceId")
        if not isinstance(source_id, str) or not source_id:
            raise ValueError(f"{path}: verification row without sourceId")
        if source_id in verified:
            raise ValueError(f"{path}: duplicate verification sourceId {source_id}")
        verified[source_id] = row
    return verified


def load_community_votes(path: Path) -> tuple[dict[str, dict], str | None]:
    if not path.exists():
        print(f"Community votes file not found, continuing without it: {path}")
        return {}, None
    data = load_json(path)
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ValueError(f"{path}: unsupported community votes schema")
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError(f"{path}: community votes items missing")
    generated_at = data.get("generatedAt")
    if not isinstance(generated_at, str) or not generated_at:
        generated_at = None
    votes: dict[str, dict] = {}
    for row in items:
        if not isinstance(row, dict):
            raise ValueError(f"{path}: invalid community vote row")
        item_id = row.get("id")
        if not isinstance(item_id, str) or not item_id:
            raise ValueError(f"{path}: community vote row without id")
        if item_id in votes:
            raise ValueError(f"{path}: duplicate community vote id {item_id}")
        yes, no = row.get("yes"), row.get("no")
        if (
            isinstance(yes, bool)
            or not isinstance(yes, int)
            or yes < 0
            or isinstance(no, bool)
            or not isinstance(no, int)
            or no < 0
        ):
            raise ValueError(f"{path}: invalid vote counts for {item_id}")
        if yes + no > 0:
            votes[item_id] = {"yes": yes, "no": no}
    return votes, generated_at


def load_admin_overrides(path: Path) -> list[dict]:
    if not path.exists():
        print(f"Admin overrides file not found, continuing without it: {path}")
        return []
    data = load_json(path)
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ValueError(f"{path}: unsupported admin overrides schema")
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError(f"{path}: admin override items missing")
    overrides: list[dict] = []
    seen: set[str] = set()
    for row in items:
        if not isinstance(row, dict):
            raise ValueError(f"{path}: invalid admin override row")
        target = row.get("id")
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"{path}: admin override row without id")
        target = target.strip()
        if target in seen:
            raise ValueError(f"{path}: duplicate admin override id {target}")
        seen.add(target)
        override: dict = {"id": target}
        if "heavyCandidate" in row:
            if not isinstance(row["heavyCandidate"], bool):
                raise ValueError(f"{path}: invalid heavyCandidate for {target}")
            override["heavyCandidate"] = row["heavyCandidate"]
        if "communityStatus" in row:
            status = row["communityStatus"]
            if status not in COMMUNITY_STATUSES:
                raise ValueError(f"{path}: invalid communityStatus for {target}")
            override["communityStatus"] = status
        if "note" in row:
            note = row["note"]
            if not isinstance(note, str):
                raise ValueError(f"{path}: invalid note for {target}")
            if note.strip():
                override["note"] = note.strip()
        if len(override) == 1:
            raise ValueError(f"{path}: admin override for {target} has no fields")
        overrides.append(override)
    return overrides


class OsmIndex:
    """Spatial grid index for nearest OSM lookups without third-party packages."""

    def __init__(self, items: list[dict]) -> None:
        self._items = items
        self._grid: dict[tuple[int, int], list[tuple[int, float, float]]] = defaultdict(list)
        self._by_name: dict[str, list[tuple[int, float, float]]] = defaultdict(list)
        for idx, item in enumerate(items):
            lat = float(item["lat"])
            lon = float(item["lon"])
            self._grid[self._key(lat, lon)].append((idx, lat, lon))
            names = {item_name(item), item.get("name")}
            for name in names:
                norm = normalize_name(name)
                if norm:
                    bucket = self._by_name[norm]
                    if not bucket or bucket[-1][0] != idx:
                        bucket.append((idx, lat, lon))
        self._cell_lat = GRID_CELL_DEG
        self._cell_lon = GRID_CELL_DEG

    @staticmethod
    def _key(lat: float, lon: float) -> tuple[int, int]:
        return (
            math.floor(lat / GRID_CELL_DEG),
            math.floor(lon / GRID_CELL_DEG),
        )

    @staticmethod
    def _ring(cy: int, cx: int, r: int):
        if r == 0:
            yield cy, cx
            return
        for y in range(cy - r, cy + r + 1):
            yield y, cx - r
            yield y, cx + r
        for x in range(cx - r + 1, cx + r):
            yield cy - r, x
            yield cy + r, x

    def nearest(self, lat: float, lon: float) -> tuple[int | None, float]:
        cy, cx = self._key(lat, lon)
        best_idx: int | None = None
        best_dist = math.inf
        r = 0
        while r <= 500:
            for key in self._ring(cy, cx, r):
                for idx, olat, olon in self._grid.get(key, ()):
                    dist = haversine_m(lat, lon, olat, olon)
                    if dist < best_dist:
                        best_dist = dist
                        best_idx = idx
            if best_idx is not None and best_dist <= r * OUTSIDE_MIN_KM_PER_RING * 1000.0:
                return best_idx, best_dist
            r += 1
        if best_idx is None:
            return None, math.inf
        return best_idx, best_dist

    def nearest_with_name(
        self, norm_name: str, lat: float, lon: float, max_distance_m: float
    ) -> tuple[int | None, float]:
        if not norm_name:
            return None, math.inf
        best_idx: int | None = None
        best_dist = math.inf
        for idx, olat, olon in self._by_name.get(norm_name, ()):
            dist = haversine_m(lat, lon, olat, olon)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_dist <= max_distance_m:
            return best_idx, best_dist
        return None, best_dist


def derive_review_status(verification: dict | None) -> str:
    if verification:
        if verification.get("heavyVerified") is True:
            return "verified"
        if verification.get("suitability") == "restricted_review":
            return "restricted_review"
    return "candidate_unreviewed"


def unique_strings(values) -> list[str]:
    result: list[str] = []
    for value in values:
        if isinstance(value, str) and value and value not in result:
            result.append(value)
    return result


def apply_verification(target: dict, verifications: list[dict]) -> None:
    if not verifications:
        return
    exists_vals = [v.get("existsVerified") for v in verifications if v.get("existsVerified") is not None]
    if exists_vals:
        target["existsVerified"] = any(v is True for v in exists_vals)
    heavy_vals = [v.get("heavyVerified") for v in verifications if v.get("heavyVerified") is not None]
    if heavy_vals:
        target["heavyVerified"] = any(v is True for v in heavy_vals)
    suitability_vals = unique_strings(v.get("suitability") for v in verifications)
    if suitability_vals:
        if "restricted_review" in suitability_vals:
            target["suitability"] = "restricted_review"
        else:
            target["suitability"] = suitability_vals[0]
    sources = unique_strings(v.get("verificationSource") for v in verifications)
    if sources:
        target["verificationSource"] = " | ".join(sources)
    notes = unique_strings(v.get("notes") for v in verifications)
    if notes:
        target["verificationNotes"] = " | ".join(notes)
    target["reviewStatus"] = derive_review_status(target)


def tievelho_feature_record(feature: dict, verification: dict | None) -> dict | None:
    if not isinstance(feature, dict):
        return None
    props = feature.get("properties")
    if not isinstance(props, dict):
        return None
    geom = feature.get("geometry")
    if not isinstance(geom, dict):
        return None
    coords = geom.get("coordinates")
    if not isinstance(coords, list) or len(coords) < 2:
        return None
    lon_raw, lat_raw = coords[0], coords[1]
    if isinstance(lon_raw, bool) or isinstance(lat_raw, bool):
        return None
    if not isinstance(lon_raw, (int, float)) or not isinstance(lat_raw, (int, float)):
        return None
    lon, lat = float(lon_raw), float(lat_raw)
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    raw_type = props.get("tyyppi")
    raw_name = props.get("rakenteelliset_ominaisuudet_nimi")
    name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
    oid = props.get("oid")
    oid = str(oid) if oid not in (None, "") else f"{lat:.5f}:{lon:.5f}"
    return {
        "oid": oid,
        "lat": lat,
        "lon": lon,
        "name": name,
        "raw_type": raw_type,
        "kind": map_kind(raw_type),
        "props": props,
        "verification": verification,
    }


def community_status_for(votes: dict) -> str:
    yes, no = votes["yes"], votes["no"]
    total = yes + no
    if yes >= COMMUNITY_MIN_DEVICES and yes / total >= COMMUNITY_APPROVAL_RATIO:
        return "supported"
    if no >= COMMUNITY_MIN_DEVICES and no / total >= COMMUNITY_APPROVAL_RATIO:
        return "rejected"
    return "mixed"


def apply_community_votes(
    items: list[dict], community_votes: dict[str, dict], stats: Counter
) -> None:
    for item in items:
        votes = community_votes.get(item.get("id"))
        if votes is None:
            continue
        item["communityVotes"] = {"yes": votes["yes"], "no": votes["no"]}
        status = community_status_for(votes)
        item["communityStatus"] = status
        stats["communityVotesApplied"] += 1
        stats[f"community{status.capitalize()}"] += 1
        if item.get("heavyVerified") is None:
            if status == "supported":
                item["heavyCandidate"] = True
            elif status == "rejected":
                item["heavyCandidate"] = False


def override_matches_item(override_id: str, item: dict) -> bool:
    item_id = item.get("id")
    if override_id.startswith("osm_"):
        return item_id == override_id
    oid = (
        override_id[len("tievelho:"):]
        if override_id.startswith("tievelho:")
        else override_id
    )
    if item_id == f"tievelho:{oid}":
        return True
    refs = (item.get("externalRefs") or {}).get("tievelho")
    return isinstance(refs, list) and oid in refs


def apply_admin_overrides(
    items: list[dict], admin_overrides: list[dict], stats: Counter
) -> None:
    for override in admin_overrides:
        matched = 0
        for item in items:
            if not override_matches_item(override["id"], item):
                continue
            matched += 1
            applied: dict = {}
            if "heavyCandidate" in override:
                item["heavyCandidate"] = override["heavyCandidate"]
                applied["heavyCandidate"] = override["heavyCandidate"]
            if "communityStatus" in override:
                item["communityStatus"] = override["communityStatus"]
                applied["communityStatus"] = override["communityStatus"]
            if "note" in override:
                applied["note"] = override["note"]
            item["adminOverride"] = applied
            stats["adminOverridesApplied"] += 1
        if matched == 0:
            stats["adminOverridesUnmatched"] += 1
            print(f"Warning: admin override target not found: {override['id']}")


def merge(
    osm_payload: dict,
    osm_items: list[dict],
    tievelho_features: list[dict],
    verified: dict[str, dict],
    *,
    include_other_areas: bool = INCLUDE_OTHER_AREAS,
    match_distance_m: float = MATCH_DISTANCE_M,
    name_match_distance_m: float = NAME_MATCH_DISTANCE_M,
    community_votes: dict[str, dict] | None = None,
    community_generated_at: str | None = None,
    admin_overrides: list[dict] | None = None,
) -> tuple[dict, dict]:
    index = OsmIndex(osm_items)
    matched_by_osm: dict[int, list[dict]] = defaultdict(list)
    added: list[dict] = []
    stats = Counter()
    seen_oids: set[str] = set()

    for feature in tievelho_features:
        record = tievelho_feature_record(feature, None)
        if record is None:
            stats["skippedInvalid"] += 1
            continue
        oid = record["oid"]
        raw_type = record["raw_type"]
        if record["props"].get("loppu") is not None:
            stats["skippedExpired"] += 1
            continue
        if raw_type == "Muu alue" and not include_other_areas:
            stats["skippedOtherType"] += 1
            continue
        if oid in seen_oids:
            raise ValueError(f"Duplicate Tievelho OID: {oid}")
        seen_oids.add(oid)
        stats["processed"] += 1
        record["verification"] = verified.get(oid)

        lat, lon = record["lat"], record["lon"]
        nearest_idx, nearest_dist = index.nearest(lat, lon)
        match_idx: int | None = None
        match_reason = ""
        if nearest_idx is not None and nearest_dist <= match_distance_m:
            match_idx = nearest_idx
            match_reason = "distance"
        else:
            norm = normalize_name(record["name"])
            if len(norm) >= 3:
                name_idx, _ = index.nearest_with_name(
                    norm, lat, lon, name_match_distance_m
                )
                if name_idx is not None:
                    match_idx = name_idx
                    match_reason = "name"

        if match_idx is not None:
            record["matchReason"] = match_reason
            matched_by_osm[match_idx].append(record)
            stats["matchedFeatures"] += 1
            continue

        candidate = build_candidate(record)
        added.append(candidate)
        stats["added"] += 1
        if candidate.get("heavyCandidate"):
            stats["addedHeavy"] += 1

    for idx, records in matched_by_osm.items():
        enrich_osm_item(osm_items[idx], sorted(records, key=lambda r: r["oid"]), stats)

    added.sort(key=lambda item: item["id"])
    stats["matchedOsmItems"] = len(matched_by_osm)
    stats["manyToOneOsmItems"] = sum(1 for records in matched_by_osm.values() if len(records) > 1)
    stats["matchedExtraRefs"] = sum(max(0, len(records) - 1) for records in matched_by_osm.values())
    if stats["processed"] != stats["matchedFeatures"] + stats["added"]:
        raise AssertionError("Tievelho feature accounting mismatch")

    generated_at = datetime.now(timezone.utc).isoformat()
    items = osm_items + added
    apply_community_votes(items, community_votes or {}, stats)
    apply_admin_overrides(items, admin_overrides or [], stats)
    stats["communityVotesUnmatched"] = max(
        0, len(community_votes or {}) - stats["communityVotesApplied"]
    )

    payload = {
        key: value
        for key, value in osm_payload.items()
        if key != "items"
    }
    payload["generatedAt"] = generated_at
    merge_info = {
        "tievelhoFeatures": len(tievelho_features),
        "processed": stats["processed"],
        "matchedTievelhoFeatures": stats["matchedFeatures"],
        "matchedOsmItems": stats["matchedOsmItems"],
        "manyToOneOsmItems": stats["manyToOneOsmItems"],
        "addedTievelho": stats["added"],
        "addedTievelhoHeavy": stats["addedHeavy"],
        "skippedExpired": stats["skippedExpired"],
        "skippedOtherType": stats["skippedOtherType"],
        "skippedInvalid": stats["skippedInvalid"],
        "enrichedNames": stats["enrichedNames"],
        "upgradedKinds": stats["upgradedKinds"],
        "upgradedHeavy": stats["upgradedHeavy"],
        "communityVotesApplied": stats["communityVotesApplied"],
        "communitySupported": stats["communitySupported"],
        "communityRejected": stats["communityRejected"],
        "communityMixed": stats["communityMixed"],
        "communityVotesUnmatched": stats["communityVotesUnmatched"],
        "adminOverridesApplied": stats["adminOverridesApplied"],
        "adminOverridesUnmatched": stats["adminOverridesUnmatched"],
        "method": (
            f"OID, distance <= {match_distance_m:g} m, "
            f"normalized name <= {name_match_distance_m:g} m; "
            "many-to-one references stored as externalRefs.tievelho list"
        ),
    }
    if community_generated_at:
        merge_info["communityVotesGeneratedAt"] = community_generated_at
    payload["mergeInfo"] = merge_info
    payload["items"] = items
    return payload, dict(stats)


def build_candidate(record: dict) -> dict:
    oid = record["oid"]
    props = record["props"]
    verification = record["verification"]
    kind = record["kind"]
    verified_heavy = verification.get("heavyVerified") if verification else None
    if verified_heavy is True:
        heavy_candidate = True
    elif verified_heavy is False:
        heavy_candidate = False
    else:
        heavy_candidate = kind in HEAVY_KINDS or is_main_road_parking(record)
    candidate: dict = {
        "id": f"tievelho:{oid}",
        "lat": record["lat"],
        "lon": record["lon"],
        "kind": kind,
        "heavyCandidate": heavy_candidate,
        "source": "Tievelho",
        "sources": ["Tievelho"],
        "sourceId": oid,
        "reviewStatus": "candidate_unreviewed",
    }
    if record["name"]:
        candidate["name"] = record["name"]
        candidate["name:fi"] = record["name"]
    raw_type = record["raw_type"]
    if isinstance(raw_type, str) and raw_type:
        candidate["tievelhoType"] = raw_type
    for source_key, target_key in (
        ("sijainti_tie", "road"),
        ("sijaintitarkenne_puoli", "side"),
        ("talvikunnossapito", "winterMaintenance"),
    ):
        value = props.get(source_key)
        if value is not None:
            candidate[target_key] = value
    apply_verification(candidate, [verification] if verification else [])
    return candidate


def enrich_osm_item(item: dict, records: list[dict], stats: Counter) -> None:
    sources = item.get("sources")
    if not isinstance(sources, list) or not sources:
        sources = [item.get("source") or "OpenStreetMap"]
    if "Tievelho" not in sources:
        sources.append("Tievelho")
    item["sources"] = sources
    item.setdefault("source", "OpenStreetMap")
    refs = sorted({r["oid"] for r in records})
    item.setdefault("externalRefs", {})["tievelho"] = refs
    types = sorted({r["raw_type"] for r in records if isinstance(r["raw_type"], str) and r["raw_type"]})
    if types:
        item["tievelhoTypes"] = types

    names = unique_strings(r["name"] for r in records)
    if names and not item_name(item):
        joined = " / ".join(names)
        item["name"] = joined
        item["name:fi"] = joined
        stats["enrichedNames"] += 1

    road = next(
        (v for v in (tievelho_road_number(r) for r in records) if v is not None),
        None,
    )
    if road is not None:
        item["road"] = road
    side = first_tievelho_string(records, "sijaintitarkenne_puoli")
    if side is not None:
        item["side"] = side
    winter_maintenance = first_tievelho_string(records, "talvikunnossapito")
    if winter_maintenance is not None:
        item["winterMaintenance"] = winter_maintenance

    old_kind = item.get("kind") or "parking"
    new_kind = old_kind
    for record in records:
        candidate_kind = record["kind"]
        if KIND_PRIORITY.get(candidate_kind, 0) > KIND_PRIORITY.get(new_kind, 0):
            new_kind = candidate_kind
    if new_kind != old_kind:
        item["kind"] = new_kind
        stats["upgradedKinds"] += 1

    verifications = [r["verification"] for r in records if r["verification"]]
    apply_verification(item, verifications)

    old_heavy = bool(item.get("heavyCandidate", False))
    verified_heavy = item.get("heavyVerified")
    main_road_parking = any(is_main_road_parking(r) for r in records)
    if verified_heavy is True:
        new_heavy = True
    elif verified_heavy is False:
        new_heavy = False
    else:
        blocked = item.get("hgv") in ("no", "private") or item.get("access") in ("no", "private")
        if not blocked and (item.get("kind") in HEAVY_KINDS or main_road_parking):
            new_heavy = True
        else:
            new_heavy = old_heavy
    item["heavyCandidate"] = new_heavy
    if new_heavy and not old_heavy:
        stats["upgradedHeavy"] += 1
        if main_road_parking and "reviewStatus" not in item:
            item["reviewStatus"] = "candidate_unreviewed"


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--osm", type=Path, default=Path("parking_fi.json"))
    parser.add_argument("--tievelho", type=Path, default=Path("tievelho_palvelualueet.json"))
    parser.add_argument("--verified", type=Path, default=Path("parking_verified_fi.json"))
    parser.add_argument("--community-votes", type=Path, default=DEFAULT_COMMUNITY_VOTES)
    parser.add_argument("--admin-overrides", type=Path, default=DEFAULT_ADMIN_OVERRIDES)
    parser.add_argument("--output", type=Path, default=Path("parking_fi.json"))
    parser.add_argument("--manifest", type=Path, default=Path("parking_manifest.json"))
    parser.add_argument("--release-url", default=None)
    parser.add_argument("--include-other-areas", action="store_true", default=INCLUDE_OTHER_AREAS)
    parser.add_argument("--match-distance-m", type=float, default=MATCH_DISTANCE_M)
    parser.add_argument("--name-match-distance-m", type=float, default=NAME_MATCH_DISTANCE_M)
    args = parser.parse_args()

    osm_payload, osm_items = load_osm(args.osm)
    tievelho_features = load_tievelho(args.tievelho)
    verified = load_verified(args.verified)
    community_votes, community_generated_at = load_community_votes(args.community_votes)
    admin_overrides = load_admin_overrides(args.admin_overrides)

    manifest_url = args.release_url
    if manifest_url is None and args.manifest.exists():
        existing = load_json(args.manifest)
        if not isinstance(existing, dict) or not isinstance(existing.get("url"), str) or not existing["url"]:
            parser.error(f"invalid existing manifest: {args.manifest}")
        manifest_url = existing["url"]
    if not manifest_url:
        parser.error("manifest URL missing: provide --release-url or an existing --manifest")

    payload, stats = merge(
        osm_payload,
        osm_items,
        tievelho_features,
        verified,
        include_other_areas=args.include_other_areas,
        match_distance_m=args.match_distance_m,
        name_match_distance_m=args.name_match_distance_m,
        community_votes=community_votes,
        community_generated_at=community_generated_at,
        admin_overrides=admin_overrides,
    )
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    write_atomic(args.output, raw)
    digest = hashlib.sha256(raw).hexdigest()

    manifest = {
        "schemaVersion": 1,
        "mergeVersion": 1,
        "url": manifest_url,
        "sha256": digest,
        "itemCount": len(payload["items"]),
        "count": len(payload["items"]),
        "sizeBytes": len(raw),
        "generatedAt": payload["generatedAt"],
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_atomic(args.manifest, manifest_bytes)

    print(
        f"Merge complete: OSM={len(osm_items)}, Tievelho features={len(tievelho_features)}, "
        f"processed={stats['processed']}, matchedOsmItems={stats['matchedOsmItems']}, "
        f"manyToOne={stats['manyToOneOsmItems']} (+{stats['matchedExtraRefs']} extra refs), "
        f"added={stats['added']} (heavy={stats['addedHeavy']}), "
        f"enrichedNames={stats['enrichedNames']}, upgradedKinds={stats['upgradedKinds']}, "
        f"upgradedHeavy={stats['upgradedHeavy']}, "
        f"communityVotes={stats.get('communityVotesApplied', 0)}, "
        f"adminOverrides={stats.get('adminOverridesApplied', 0)}, "
        f"total={len(payload['items'])}"
    )
    print(f"Wrote {args.output} ({len(raw)} bytes, SHA256 {digest})")
    print(f"Wrote {args.manifest}")


if __name__ == "__main__":
    main()
