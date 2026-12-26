#!/usr/bin/env python3
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SOURCE_URL = "https://kinolights.com/explore"
GRAPHQL_URL = "https://api.kinolights.com/graphql"
OUTPUT_FILE = Path("data/kinolights-kr-dramas.json")
RAW_FILE = Path("data/kinolights-kr-dramas-raw.json")
IGNORED_FILE = Path("data/kinolights-kr-dramas-ignored.json")
TMDB_BASE = os.environ.get("TMDB_API_BASE", "https://api.themoviedb.org/3").rstrip("/")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TYPE_MAP = {
    "드라마": "剧集",
    "영화": "电影",
    "예능": "真人秀",
    "애니메이션": "动画",
    "시사/교양": "纪录片",
    "공연": "演出",
}
PROVIDER_NAMES = {
    4: "Netflix",
    10: "TVING",
    8: "Wavve",
    14: "Coupang Play",
    17: "Disney+",
    5: "Watcha",
    2: "Apple TV",
    9: "Amazon Prime Video",
    16: "Apple TV+",
    12: "Laftel",
    19: "YouTube",
    20: "Vigloo",
    9999: "Box Office",
}
CONTENT_TYPES = [101, 103]
KST = timezone(timedelta(hours=9))
COUNT_QUERY = (
    "query Count($contentTypes: [Int!], $nations: [Int!]) {"
    " exploreContentCountV2(contentTypes: $contentTypes, nations: $nations) }"
)
LIST_QUERY = (
    "query Explore($limit: Int = 100, $offset: Int = 0, $openYearRange: IntRangeInput,"
    " $orderBy: ExploreMoviesOrderType = YESTERDAY_VIEW_COUNT, $orderOption: OrderOptionType = DESC) {"
    " exploreContentsV2(limit: $limit, offset: $offset, openYearRange: $openYearRange,"
    "  orderBy: $orderBy, orderOption: $orderOption, contentTypes: [101, 103], nations: [67897]) {"
    "  id titleKr contentTypes genres openYear certifiedAt indexRatingScore indexRatingType"
    "  starRatingScore isInTheaters posterImage { id pathUrl } mainStillCutImage { id pathUrl }"
    "  titleLogoImage { id pathUrl }"
    "  vodOfferItems { id providerId providerTechnicalName monetizationType openDate expireDate }"
    "  rankingBadge { badgeType subject } taxonomy { id category value }"
    " }"
    "}"
)


def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def title_key(value):
    return re.sub(r"[^\w]+", "", str(value or "").casefold(), flags=re.UNICODE)


def request_json(url, *, data=None, headers=None, timeout=30, retries=4):
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=request_headers)
    for attempt in range(retries):
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 429:
                retry_after = error.headers.get("Retry-After")
                time.sleep(min(float(retry_after or 3), 15))
            elif attempt == retries - 1:
                raise
            else:
                time.sleep(1.5 ** attempt)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 ** attempt)


def graphql(query, variables=None):
    payload = request_json(
        GRAPHQL_URL,
        data={"query": query, "variables": variables or {}},
        headers={"Origin": "https://kinolights.com", "Referer": SOURCE_URL},
    )
    if payload.get("errors"):
        raise RuntimeError(str(payload["errors"])[:200])
    return payload.get("data") or {}


def fetch_count():
    data = graphql(COUNT_QUERY, {"contentTypes": CONTENT_TYPES, "nations": [67897]})
    return int(data.get("exploreContentCountV2") or 0)


def fetch_page(offset, year_range=None, order_by="YESTERDAY_VIEW_COUNT", order_option="DESC"):
    variables = {
        "limit": 100,
        "offset": offset,
        "orderBy": order_by,
        "orderOption": order_option,
    }
    if year_range is not None:
        variables["openYearRange"] = year_range
    return graphql(LIST_QUERY, variables).get("exploreContentsV2") or []


def fetch_year(year, count):
    items = []
    for offset in range(0, count, 100):
        page = fetch_page(offset, {"start": year, "end": year})
        items.extend(page)
        if len(page) < 100:
            break
    return items


def fetch_all_items():
    """Fetch every Korean drama, splitting by year because Kinolights caps offset at 1100."""
    years = list(range(1970, 2028))
    with ThreadPoolExecutor(max_workers=6) as executor:
        counts = {}
        futures = {
            executor.submit(fetch_count_year, year): year for year in years
        }
        for future in as_completed(futures):
            year = futures[future]
            counts[year] = future.result()
    items = []
    seen = set()
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(fetch_year, year, count) for year, count in counts.items() if count]
        for future in as_completed(futures):
            for item in future.result():
                if item.get("id") and item["id"] not in seen:
                    seen.add(item["id"])
                    items.append(item)

    # Future / unknown-year entries are returned separately by Kinolights.
    for item in fetch_page(0, {"start": 2027, "end": 2027}):
        if item.get("id") and item["id"] not in seen:
            seen.add(item["id"])
            items.append(item)
    try:
        null_years = fetch_page(0, None, "OPEN_YEAR", "ASC")
    except Exception:
        null_years = []
    for item in null_years:
        if item.get("id") and not item.get("openYear") and item["id"] not in seen:
            seen.add(item["id"])
            items.append(item)

    items.sort(key=lambda item: (
        -(int(item["openYear"]) if str(item.get("openYear") or "").isdigit() else 0),
        -float(item.get("indexRatingScore") or 0),
        item.get("titleKr") or "",
    ))
    return items


def fetch_count_year(year):
    query = (
        "query Count($yearRange: IntRangeInput) {"
        " exploreContentCountV2(contentTypes: [101, 103], nations: [67897], openYearRange: $yearRange) }"
    )
    data = graphql(query, {"yearRange": {"start": year, "end": year}})
    return int(data.get("exploreContentCountV2") or 0)


def tmdb_get(path, params):
    api_key = os.environ.get("TMDB_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("TMDB_API_KEY is required")
    headers = {}
    query = dict(params)
    if api_key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        query["api_key"] = api_key
    url = f"{TMDB_BASE}/{path}?{urlencode(query)}"
    return request_json(url, headers=headers, retries=5)


def search_candidates(title, media_type):
    def run(query):
        return tmdb_get(f"search/{media_type}", {
            "query": query,
            "language": "ko-KR",
            "include_adult": "false",
        }).get("results", [])

    results = run(title)
    # Most items match on the first query; only try spelling variants when needed.
    if results:
        return results
    queries = [title]
    stem = re.split(r"\s+[-:–]\s+|:\s*", title)[0].strip()
    stem = re.sub(r"\s*시즌\s*\d+.*$", "", stem).strip()
    if stem and title_key(stem) != title_key(title):
        queries.append(stem)
    compact = re.sub(r"\s+", "", title)
    if compact and compact not in queries:
        queries.append(compact)
    for query in queries[1:]:
        for candidate in run(query):
            if candidate.get("id") not in {item.get("id") for item in results}:
                results.append(candidate)
        if results:
            return results
    # Korean titles often differ from TMDB only by one space ("두 번째" vs "두번째").
    for match in list(re.finditer(r"\s+", title))[:4]:
        variant = title[:match.start()] + title[match.end():]
        if variant in queries:
            continue
        queries.append(variant)
        for candidate in run(variant):
            if candidate.get("id") not in {item.get("id") for item in results}:
                results.append(candidate)
        if results:
            break
    return results

def is_korean_detail(detail, media_type):
    if not detail:
        return False
    if detail.get("original_language") == "ko":
        return True
    return media_type == "tv" and "KR" in (detail.get("origin_country") or [])


def tv_air_dates(detail, today=None):
    today = today or datetime.now(KST).strftime("%Y-%m-%d")
    seasons = [
        season for season in (detail.get("seasons") or [])
        if (season.get("season_number") or 0) > 0
        and season.get("air_date")
        and season["air_date"] <= today
    ]
    last_episode = detail.get("last_episode_to_air") or {}
    episode_date = last_episode.get("air_date") or ""
    if episode_date and episode_date > today:
        episode_date = ""
    season_date = ""
    season_number = last_episode.get("season_number")
    if season_number and season_number > 0:
        matched = [season for season in seasons if season.get("season_number") == season_number]
        if matched:
            season_date = matched[0]["air_date"]
    if not season_date and seasons:
        season_date = max(seasons, key=lambda season: season.get("season_number") or 0).get("air_date") or ""
    return season_date, episode_date


def tmdb_metadata(candidate, media_type):
    localized = tmdb_get(f"{media_type}/{candidate['id']}", {
        "language": "zh-CN",
        "append_to_response": "translations",
    })
    translations = localized.get("translations", {}).get("translations", [])
    title_field = "title" if media_type == "movie" else "name"
    original_language = candidate.get("original_language") or localized.get("original_language") or ""

    def translation(language, countries=()):
        matches = [entry for entry in translations if entry.get("iso_639_1") == language]
        if countries:
            preferred = [entry for entry in matches if entry.get("iso_3166_1") in countries]
            if preferred:
                matches = preferred
        return matches[0].get("data", {}) if matches else {}

    simplified = translation("zh", ("CN", "SG"))
    traditional = translation("zh", ("TW", "HK"))
    original = translation(original_language)
    english = translation("en", ("US", "GB"))

    def has_han(value):
        return bool(re.search(r"[\u3400-\u9fff]", str(value or "")))

    candidates = [
        simplified.get(title_field),
        localized.get(title_field) if has_han(localized.get(title_field)) else None,
        traditional.get(title_field),
        original.get(title_field),
        english.get(title_field),
        candidate.get("original_title") or candidate.get("original_name"),
        candidate.get(title_field),
    ]
    title = next((clean_text(value) for value in candidates if clean_text(value)), "") or clean_text(candidate.get(title_field))

    overview_candidates = [
        simplified.get("overview"),
        localized.get("overview") if has_han(localized.get("overview")) else None,
        traditional.get("overview"),
        original.get("overview"),
        english.get("overview"),
        localized.get("overview"),
        candidate.get("overview"),
    ]
    overview = next((clean_text(value) for value in overview_candidates if clean_text(value)), "")
    release_date = (
        localized.get("release_date")
        or localized.get("first_air_date")
        or candidate.get("release_date")
        or candidate.get("first_air_date")
        or ""
    )
    rating = localized.get("vote_average")
    if rating is None:
        rating = candidate.get("vote_average")
    return {
        "title": title,
        "tmdbTitle": title,
        "tmdbId": candidate.get("id"),
        "mediaType": media_type,
        "posterPath": localized.get("poster_path") or candidate.get("poster_path"),
        "backdropPath": localized.get("backdrop_path") or candidate.get("backdrop_path"),
        "releaseDate": release_date,
        "rating": rating,
        "description": overview,
        "isKorean": is_korean_detail(localized, media_type),
        "latestAiredSeasonAirDate": tv_air_dates(localized)[0] if media_type == "tv" else "",
        "lastEpisodeAirDate": tv_air_dates(localized)[1] if media_type == "tv" else "",
    }


def match_tmdb(item):
    title = clean_text(item.get("titleKr"))
    if not title:
        return None
    target = title_key(title)
    stem = re.sub(r"\s*시즌\s*\d+.*$", "", re.split(r"\s+[-:–]\s+|:\s*", title)[0]).strip()
    stem_target = title_key(stem)
    year = int(item["openYear"]) if str(item.get("openYear") or "").isdigit() else 0
    raw_types = item.get("contentTypes") or []
    media_types = ("tv",) if "예능" in raw_types else ("tv", "movie")
    for media_type in media_types:
        try:
            candidates = search_candidates(title, media_type)
        except Exception as error:
            print(f"TMDB search failed for {title}: {error}", file=sys.stderr)
            continue
        matches = []
        for search_rank, candidate in enumerate(candidates):
            names = [candidate.get(key) for key in ("title", "name", "original_title", "original_name")]
            normalized = [title_key(name) for name in names if name]
            similarity = max((SequenceMatcher(None, target, name).ratio() for name in normalized), default=0)
            exact = target in normalized
            stem_exact = bool(stem_target and stem_target != target and stem_target in normalized)
            if not exact and not stem_exact and similarity < 0.82:
                continue
            release_date = candidate.get("release_date") or candidate.get("first_air_date") or ""
            candidate_year = int(release_date[:4]) if release_date[:4].isdigit() else 0
            year_diff = abs(candidate_year - year) if year and candidate_year else 50
            matches.append((
                not exact,
                not stem_exact if not exact else False,
                media_type != "tv",
                year_diff,
                search_rank,
                -similarity,
                -float(candidate.get("popularity") or 0),
                candidate,
                media_type,
            ))
        matches.sort(key=lambda value: value[:7])
        for value in matches:
            try:
                tmdb = tmdb_metadata(value[7], value[8])
            except Exception as error:
                print(f"TMDB detail failed for {title}: {error}", file=sys.stderr)
                continue
            if tmdb.get("isKorean"):
                return tmdb
    return None

def mapped_types(content_types):
    values = []
    for raw_type in content_types or []:
        value = TYPE_MAP.get(raw_type, raw_type)
        if value and value not in values:
            values.append(value)
    return values


def providers_of(item):
    result = []
    seen = set()
    for offer in item.get("vodOfferItems") or []:
        provider_id = offer.get("providerId")
        name = PROVIDER_NAMES.get(provider_id) or clean_text(offer.get("providerTechnicalName")) or str(provider_id)
        key = (provider_id, offer.get("monetizationType"))
        if key in seen:
            continue
        seen.add(key)
        result.append({
            "providerId": provider_id,
            "name": name,
            "monetizationType": offer.get("monetizationType") or "",
        })
    return result


def build_item(raw, tmdb):
    types = mapped_types(raw.get("contentTypes"))
    primary_type = types[0] if types else ("剧集" if (tmdb or {}).get("mediaType") == "tv" else "电影")
    poster = raw.get("posterImage") or {}
    still = raw.get("mainStillCutImage") or {}
    logo = raw.get("titleLogoImage") or {}
    return {
        "kinolightsId": str(raw.get("id") or ""),
        "title": (tmdb or {}).get("title") or clean_text(raw.get("titleKr")),
        "originalTitle": clean_text(raw.get("titleKr")),
        "type": primary_type,
        "types": types,
        "contentTypes": raw.get("contentTypes") or [],
        "mediaType": (tmdb or {}).get("mediaType") or ("tv" if "剧集" in types else ""),
        "tmdbId": (tmdb or {}).get("tmdbId"),
        "openYear": raw.get("openYear"),
        "releaseDate": (tmdb or {}).get("releaseDate") or "",
        "genres": raw.get("genres") or [],
        "posterPath": (tmdb or {}).get("posterPath"),
        "backdropPath": (tmdb or {}).get("backdropPath"),
        "rating": (tmdb or {}).get("rating"),
        "latestAiredSeasonAirDate": (tmdb or {}).get("latestAiredSeasonAirDate") or "",
        "lastEpisodeAirDate": (tmdb or {}).get("lastEpisodeAirDate") or "",
        "description": (tmdb or {}).get("description") or "",
        "posterUrl": poster.get("pathUrl") or "",
        "mainStillCutUrl": still.get("pathUrl") or "",
        "titleLogoUrl": logo.get("pathUrl") or "",
        "providers": providers_of(raw),
        "indexRatingScore": raw.get("indexRatingScore"),
        "indexRatingType": raw.get("indexRatingType"),
        "certifiedAt": raw.get("certifiedAt"),
        "isInTheaters": bool(raw.get("isInTheaters")),
    }


def load_json(path, default):
    if Path(path).exists():
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return default


def to_raw_shape(item):
    """Convert an already-built output item back to the fields build_item needs."""
    return {
        "id": item.get("kinolightsId"),
        "titleKr": item.get("originalTitle"),
        "contentTypes": item.get("contentTypes") or [],
        "genres": item.get("genres") or [],
        "openYear": item.get("openYear"),
        "posterImage": {"pathUrl": item.get("posterUrl") or ""},
        "mainStillCutImage": {"pathUrl": item.get("mainStillCutUrl") or ""},
        "titleLogoImage": {"pathUrl": item.get("titleLogoUrl") or ""},
        "vodOfferItems": [
            {"providerId": provider.get("providerId"), "providerTechnicalName": provider.get("name"),
             "monetizationType": provider.get("monetizationType")}
            for provider in item.get("providers") or []
        ],
        "indexRatingScore": item.get("indexRatingScore"),
        "indexRatingType": item.get("indexRatingType"),
        "certifiedAt": item.get("certifiedAt"),
        "isInTheaters": item.get("isInTheaters"),
    }


def item_dedupe_rank(item):
    return (
        bool(item.get("posterPath")),
        bool(item.get("backdropPath")),
        bool(item.get("latestAiredSeasonAirDate") if item.get("mediaType") == "tv" else item.get("releaseDate")),
        float(item.get("indexRatingScore") or 0),
        float(item.get("rating") or 0),
        str(item.get("releaseDate") or ""),
        bool(item.get("description")),
        str(item.get("kinolightsId") or ""),
    )


def dedupe_items(items, ignored):
    best = {}
    for item in sorted(items, key=item_dedupe_rank, reverse=True):
        key = f"{item.get('mediaType')}:{item.get('tmdbId')}"
        if key in best:
            if item.get("kinolightsId"):
                ignored.add(str(item["kinolightsId"]))
            continue
        best[key] = item
    return list(best.values())


def refresh_tv_air_dates(items, workers):
    """Refresh latest aired season/episode dates even when no new titles were added."""
    tv_items = [item for item in items if item.get("mediaType") == "tv" and item.get("tmdbId")]
    if not tv_items:
        return 0
    details = {}

    def fetch_detail(tmdb_id):
        try:
            return tmdb_id, tmdb_get(f"tv/{tmdb_id}", {"language": "zh-CN"})
        except Exception as error:
            print(f"TMDB air-date refresh failed for tv/{tmdb_id}: {error}", file=sys.stderr)
            return tmdb_id, None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_detail, item["tmdbId"]): item for item in tv_items}
        for future in as_completed(futures):
            tmdb_id, detail = future.result()
            if detail:
                details[tmdb_id] = detail

    changed = 0
    for item in tv_items:
        detail = details.get(item["tmdbId"])
        if not detail:
            continue
        season_date, episode_date = tv_air_dates(detail)
        if item.get("latestAiredSeasonAirDate") != season_date:
            item["latestAiredSeasonAirDate"] = season_date
            changed += 1
        if item.get("lastEpisodeAirDate") != episode_date:
            item["lastEpisodeAirDate"] = episode_date
            changed += 1
    return changed


def enrich_new(raw_items, existing, state_path, workers):
    existing_by_id = {str(item.get("kinolightsId")): item for item in existing if item.get("kinolightsId")}
    ignored_doc = load_json(IGNORED_FILE, {})
    ignored = {str(value) for value in ignored_doc.get("ids", []) if value}
    state = load_json(state_path, {}) if state_path else {}
    pending = [
        item for item in raw_items
        if str(item.get("id")) not in existing_by_id and str(item.get("id")) not in ignored
    ]
    print(f"Kinolights Korean dramas: {len(raw_items)} source, {len(existing_by_id)} kept, {len(pending)} new to check", flush=True)
    results = {}
    if pending:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {}
            for item in pending:
                key = str(item.get("id"))
                if key in state:
                    results[key] = state[key]
                else:
                    futures[executor.submit(match_tmdb, item)] = item
            processed = len(results)
            for future in as_completed(futures):
                item = futures[future]
                key = str(item.get("id"))
                try:
                    results[key] = future.result()
                except Exception as error:
                    print(f"TMDB failed for {item.get('titleKr')}: {error}", file=sys.stderr)
                    results[key] = None
                processed += 1
                if processed % 200 == 0:
                    print(f"  checked {processed}/{len(pending)}", flush=True)
                    if state_path:
                        state.update({k: v for k, v in results.items() if k not in state})
                        Path(state_path).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if state_path:
        Path(state_path).parent.mkdir(parents=True, exist_ok=True)
        state.update({k: v for k, v in results.items() if k not in state})
        Path(state_path).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    items = list(existing)
    for raw in pending:
        key = str(raw.get("id"))
        tmdb = results.get(key)
        if (
            not (tmdb or {}).get("tmdbId")
            or not tmdb.get("isKorean")
            or (not tmdb.get("posterPath") and not tmdb.get("backdropPath"))
        ):
            ignored.add(key)
            continue
        items.append(build_item(raw, tmdb))
    items = dedupe_items(items, ignored)
    items.sort(key=lambda item: (
        -(int(item["openYear"]) if str(item.get("openYear") or "").isdigit() else 0),
        -float(item.get("indexRatingScore") or 0),
        item.get("originalTitle") or "",
    ))
    ignored_doc = {
        "schemaVersion": 1,
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": "Kinolights IDs discarded for no valid Korean TMDB match, missing posters, or duplicate TMDB title",
        "ids": sorted(ignored),
    }
    IGNORED_FILE.parent.mkdir(parents=True, exist_ok=True)
    IGNORED_FILE.write_text(json.dumps(ignored_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return items, ignored

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from-raw", help="Use a local raw Kinolights JSON instead of fetching")
    parser.add_argument("--state", default="", help="Optional local TMDB resume state JSON")
    parser.add_argument("--force", action="store_true", help="Fetch and check even if total count is unchanged")
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()

    existing_doc = load_json(OUTPUT_FILE, {})
    existing = existing_doc.get("items") or []

    if args.from_raw:
        raw_doc = load_json(args.from_raw, {})
        raw_items = raw_doc.get("items") or []
        source_total = len(raw_items)
    else:
        source_total = fetch_count()
        if existing and not args.force and int(existing_doc.get("sourceTotal") or 0) == source_total:
            changed = refresh_tv_air_dates(existing, args.workers)
            if not changed:
                print(f"Kinolights Korean dramas unchanged: {source_total}", flush=True)
                return
            existing_doc["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            existing_doc["chartDate"] = datetime.now(KST).strftime("%Y-%m-%d")
            OUTPUT_FILE.write_text(json.dumps(existing_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Kinolights Korean dramas unchanged ({source_total}); refreshed {changed} air-date fields", flush=True)
            return
        raw_items = fetch_all_items()

    items, ignored = enrich_new(raw_items, existing, args.state, args.workers)
    if existing:
        refreshed = refresh_tv_air_dates(items, args.workers)
        if refreshed:
            print(f"Refreshed {refreshed} air-date fields", flush=True)
    payload = {
        "schemaVersion": 1,
        "source": "Kinolights",
        "sourceName": "Kinolights 韩国剧集与综艺库",
        "sourceUrl": SOURCE_URL,
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "chartDate": datetime.now(KST).strftime("%Y-%m-%d"),
        "filters": {
            "contentTypes": CONTENT_TYPES,
            "nations": [67897],
            "contentTypesName": "드라마 + 예능",
            "nation": "한국",
        },
        "typeMap": TYPE_MAP,
        "sourceTotal": source_total,
        "total": len(items),
        "items": items,
    }
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {OUTPUT_FILE}: {len(items)} items, {len(ignored)} discarded", flush=True)


if __name__ == "__main__":
    main()