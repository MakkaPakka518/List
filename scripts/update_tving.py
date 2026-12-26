import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SOURCE_URL = "https://kinolights.com/ranking/tving"
GRAPHQL_URL = "https://api.kinolights.com/graphql"
OUTPUT_FILE = Path("data/tving-hot.json")
CACHE_FILE = Path("data/tving-tmdb-cache.json")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CACHE_VERSION = "v1"
FALLBACK_TMDB = {
    "두 번째 시그널": {"id": 64840, "mediaType": "tv", "title": "信号 第二季"},
    "황금빛 내인생": {"id": 72707, "mediaType": "tv"},
}
KST = timezone(timedelta(hours=9))


def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def title_key(value):
    return re.sub(r"[^\w]+", "", str(value or "").casefold(), flags=re.UNICODE)


def request_json(url, *, data=None, headers=None, timeout=30):
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=request_headers)
    for attempt in range(3):
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def fetch_page():
    request = Request(SOURCE_URL, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    })
    with urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace")


def parse_rankings(html):
    """Extract the server-rendered initialRankings object from Next.js flight HTML."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r'self\.__next_f\.push\(\[1,"', html):
        start = match.end() - 1
        try:
            payload, _ = decoder.raw_decode(html, start)
        except Exception:
            continue
        marker = '"initialRankings":'
        marker_pos = payload.find(marker)
        if marker_pos < 0:
            continue
        try:
            obj, _ = decoder.raw_decode(payload, marker_pos + len(marker))
            rows = obj.get("data", {}).get("contentRankingsV2") or []
        except Exception:
            continue
        items = []
        for index, row in enumerate(rows, 1):
            content = row.get("content") or {}
            title = clean_text(content.get("titleKr"))
            if not title:
                continue
            items.append({
                "rank": index,
                "kinolightsId": str(content.get("id") or ""),
                "titleKr": title,
            })
        if items:
            return items

    # Fallback for a compact SSR payload where quotes are escaped.
    titles = [
        clean_text(value).replace(r"\"", '"')
        for value in re.findall(r'\\"titleKr\\":\\"((?:[^"\\]|\\.)*?)\\"', html)
    ]
    return [
        {"rank": index, "kinolightsId": "", "titleKr": title}
        for index, title in enumerate((value for value in titles if value), 1)
    ]


def fetch_kinolights_ranking():
    """Fetch the complete TVING ranking plus type/year hints in one GraphQL call."""
    query = (
        "query RankingDetail($rankingLimit: Int = 50, $rankingProviderIds: [Int!]) {"
        " contentRankingsV2(limit: $rankingLimit, providerIds: $rankingProviderIds) {"
        " content { id titleKr contentTypes openYear isInTheaters }"
        " }"
        "}"
    )
    payload = request_json(
        GRAPHQL_URL,
        data={
            "operationName": "RankingDetail",
            "query": query,
            "variables": {"rankingLimit": 50, "rankingProviderIds": [10]},
        },
        headers={"Origin": "https://kinolights.com", "Referer": SOURCE_URL},
    )
    items = []
    hints = {}
    for index, row in enumerate(payload.get("data", {}).get("contentRankingsV2") or [], 1):
        content = row.get("content") or {}
        content_id = str(content.get("id") or "")
        title = clean_text(content.get("titleKr"))
        if not content_id or not title:
            continue
        items.append({"rank": len(items) + 1, "kinolightsId": content_id, "titleKr": title})
        types = set(content.get("contentTypes") or [])
        if "영화" in types and not ({"드라마", "예능"} & types):
            media_hint = "movie"
        elif types:
            media_hint = "tv"
        else:
            media_hint = ""
        if content.get("isInTheaters"):
            media_hint = "movie"
        hints[content_id] = {
            "mediaHint": media_hint,
            "year": str(content.get("openYear") or ""),
            "contentTypes": sorted(types),
        }
    return items, hints


def tmdb_get(path, params):
    api_key = os.environ.get("TMDB_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("TMDB_API_KEY is required")
    headers = {"Accept": "application/json"}
    query = dict(params)
    if api_key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {api_key}"
    else:
        query["api_key"] = api_key
    url = f"https://api.themoviedb.org/3/{path}?{urlencode(query)}"
    return request_json(url, headers=headers)


def tmdb_metadata(candidate, media_type):
    localized = tmdb_get(f"{media_type}/{candidate['id']}", {
        "language": "zh-CN",
        "append_to_response": "translations,images",
        "include_image_language": "zh,null,en",
    })
    translations = localized.get("translations", {}).get("translations", [])

    def translation(language, countries=()):
        matches = [entry for entry in translations if entry.get("iso_639_1") == language]
        if countries:
            preferred = [entry for entry in matches if entry.get("iso_3166_1") in countries]
            if preferred:
                matches = preferred
        return matches[0].get("data", {}) if matches else {}

    simplified = translation("zh", ("CN", "SG"))
    traditional = translation("zh", ("TW", "HK"))
    original = translation(candidate.get("original_language", ""))
    english = translation("en", ("US", "GB"))
    title_field = "title" if media_type == "movie" else "name"
    title = (
        simplified.get(title_field)
        or traditional.get(title_field)
        or candidate.get("original_title")
        or candidate.get("original_name")
        or original.get(title_field)
        or english.get(title_field)
        or localized.get(title_field)
        or candidate.get(title_field)
        or ""
    )
    overview = (
        simplified.get("overview")
        or traditional.get("overview")
        or original.get("overview")
        or english.get("overview")
        or localized.get("overview")
        or candidate.get("overview")
        or ""
    )
    images = localized.get("images", {})

    def largest(values):
        return max(
            values,
            key=lambda image: (
                int(image.get("width") or 0) * int(image.get("height") or 0),
                float(image.get("vote_average") or 0),
            ),
            default={},
        ).get("file_path")

    posters = images.get("posters", [])
    localized_poster = localized.get("poster_path")
    localized_image = next((image for image in posters if image.get("file_path") == localized_poster), None)
    chinese_posters = [image for image in posters if image.get("iso_639_1") == "zh"]
    neutral_posters = [image for image in posters if image.get("iso_639_1") is None]
    english_posters = [image for image in posters if image.get("iso_639_1") == "en"]
    poster_path = (
        largest(neutral_posters)
        or (localized_poster if localized_image and localized_image.get("iso_639_1") == "zh" else None)
        or largest(chinese_posters)
        or largest(english_posters)
        or largest(posters)
        or localized_poster
        or candidate.get("poster_path")
    )
    backdrops = images.get("backdrops", [])
    backdrop_path = largest(backdrops) or localized.get("backdrop_path") or candidate.get("backdrop_path")
    release_date = (
        localized.get("release_date")
        or localized.get("first_air_date")
        or candidate.get("release_date")
        or candidate.get("first_air_date")
        or ""
    )
    return {
        "title": clean_text(title),
        "tmdbTitle": clean_text(title),
        "tmdbId": candidate.get("id"),
        "mediaType": media_type,
        "posterPath": poster_path,
        "backdropPath": backdrop_path,
        "releaseDate": release_date,
        "rating": localized.get("vote_average") if localized.get("vote_average") is not None else candidate.get("vote_average"),
        "description": overview,
    }


def search_candidates(title, media_type, year=""):
    queries = [title]
    stem = re.split(r"\s+[-:–]\s+|:\s*", title)[0].strip()
    if stem and title_key(stem) != title_key(title):
        queries.append(stem)
    results = []
    seen = set()
    for query in queries:
        variants = [{"query": query, "language": "ko-KR", "include_adult": "false"}]
        if year:
            dated = dict(variants[0])
            if media_type == "movie":
                dated["year"] = year
            else:
                dated["first_air_date_year"] = year
            variants.insert(0, dated)
        for params in variants:
            for candidate in tmdb_get(f"search/{media_type}", params).get("results", []):
                candidate_id = candidate.get("id")
                if candidate_id and candidate_id not in seen:
                    seen.add(candidate_id)
                    results.append(candidate)
    return results


def match_tmdb(item, hint):
    title = item["titleKr"]
    target = title_key(title)
    year = hint.get("year", "")
    media_hint = hint.get("mediaHint", "")
    media_types = [media_hint, "movie", "tv"] if media_hint in ("movie", "tv") else ["tv", "movie"]
    media_types = list(dict.fromkeys(media_types))
    matches = []
    for media_type in media_types:
        for search_rank, candidate in enumerate(search_candidates(title, media_type, year)):
            names = [candidate.get(key) for key in ("title", "name", "original_title", "original_name")]
            normalized = [title_key(name) for name in names if name]
            similarity = max((SequenceMatcher(None, target, name).ratio() for name in normalized), default=0)
            exact = target in normalized
            stem_target = title_key(re.split(r"\s+[-:–]\s+|:\s*", title)[0])
            stem_exact = bool(stem_target and stem_target != target and stem_target in normalized)
            release_date = candidate.get("release_date") or candidate.get("first_air_date") or ""
            candidate_year = int(release_date[:4]) if release_date[:4].isdigit() else 0
            year_diff = abs(candidate_year - int(year)) if year and candidate_year else 99
            if not (exact or stem_exact) and similarity < 0.7:
                continue
            matches.append((
                not exact,
                not stem_exact if not exact else False,
                media_type != media_hint if media_hint else False,
                year_diff,
                search_rank,
                -similarity,
                -int(candidate_year or 0),
                -float(candidate.get("popularity") or 0),
                candidate,
                media_type,
            ))
    if not matches:
        fallback = FALLBACK_TMDB.get(title)
        if not fallback:
            return None
        metadata = tmdb_metadata({"id": fallback["id"], "original_language": "ko"}, fallback["mediaType"])
        if fallback.get("title"):
            metadata["title"] = metadata["tmdbTitle"] = fallback["title"]
        return metadata
    matches.sort(key=lambda value: value[:8])
    return tmdb_metadata(matches[0][8], matches[0][9])


def enrich(items, hints):
    if not os.environ.get("TMDB_API_KEY", "").strip():
        raise RuntimeError("TMDB_API_KEY is required")
    cache = {}
    if CACHE_FILE.exists():
        cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    cache = {key: value for key, value in cache.items() if key.startswith(f"{CACHE_VERSION}:")}

    missing = []
    for item in items:
        hint = hints.get(item["kinolightsId"], {})
        key = f"{CACHE_VERSION}:{title_key(item['titleKr'])}:{hint.get('year', '')}:{hint.get('mediaHint', '')}"
        item["_cacheKey"] = key
        if key not in cache:
            missing.append(item)

    if missing:
        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = {
                executor.submit(match_tmdb, item, hints.get(item["kinolightsId"], {})): item
                for item in missing
            }
            for future in as_completed(futures):
                item = futures[future]
                try:
                    match = future.result()
                    if match and match.get("tmdbId"):
                        cache[item["_cacheKey"]] = match
                    else:
                        print(f"TVING TMDB unmatched: {item['titleKr']}", file=sys.stderr)
                except Exception as error:
                    print(f"TVING TMDB failed for {item['titleKr']}: {error}", file=sys.stderr)

    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    output = []
    for item in items:
        info = cache.get(item["_cacheKey"]) or {}
        hint = hints.get(item["kinolightsId"], {})
        output.append({
            "rank": item["rank"],
            "title": info.get("title") or item["titleKr"],
            "originalTitle": item["titleKr"],
            "sourceTitle": item["titleKr"],
            "tmdbId": info.get("tmdbId"),
            "mediaType": info.get("mediaType") or hint.get("mediaHint") or "tv",
            "posterPath": info.get("posterPath"),
            "backdropPath": info.get("backdropPath"),
            "releaseDate": info.get("releaseDate") or "",
            "rating": info.get("rating"),
            "description": info.get("description") or "",
        })
    return output


def main():
    html = fetch_page()
    html_items = parse_rankings(html)
    items = html_items
    hints = {}
    try:
        api_items, hints = fetch_kinolights_ranking()
        if api_items and len(api_items) >= len(html_items):
            items = api_items
    except Exception as error:
        print(f"Kinolights full ranking unavailable, using HTML fallback: {error}", file=sys.stderr)
    if not items:
        raise RuntimeError("No TVING ranking items found in Kinolights HTML or API")
    enriched = enrich(items, hints)
    payload = {
        "schemaVersion": 1,
        "source": "Kinolights",
        "sourceName": "TVING 人气榜",
        "sourceUrl": SOURCE_URL,
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "chartDate": datetime.now(KST).strftime("%Y-%m-%d"),
        "total": len(enriched),
        "matched": sum(1 for item in enriched if item.get("tmdbId")),
        "items": enriched,
    }
    OUTPUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"TVING ranking saved: {payload['total']} items, {payload['matched']} matched")


if __name__ == "__main__":
    main()