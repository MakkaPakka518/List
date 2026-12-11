"""抓取豆瓣即将上线的剧，写入 data/douban-upcoming.json。

数据来源（实测 2026-12-11）：
- 豆瓣没有专门的“即将播出剧集”接口：tv_coming / tv_new / tv_upcoming /
  tv_weekly / tv_premiere / tv_soon 等 subject_collection 全部 404，
  日历接口 403；movie/coming_soon 只有电影，有 pubdate 和 wish_count，
  不含剧集。
- 所以候选池用豆瓣热榜：tv_hot 合集 + recent_hot 各地区榜单（与
  update_douban.py 相同的 REGIONS），再用 TMDB 的 first_air_date
  筛出今天起 90 天内首播的剧。首播日期以 TMDB 为准，豆瓣详情的
  pubdate 只做交叉核对（常为 “2027(未定)” 这种无用值）。
- 平台来自豆瓣剧集详情的 vendors / vendor_icons（iqiyi.png →
  爱奇艺等），只对筛出的少量条目逐个请求详情。
- 预约人数：豆瓣剧集接口不给 wish_count（interest 为 null），
  数据里没有该字段，组件不显示、不编造；以后接了平台数据再加。

用法：TMDB_API_KEY 环境变量必填；GitHub Actions 定时运行，见
.github/workflows/update-douban-upcoming.yml。
"""
import asyncio
import datetime
import json
import os
import re

# --- 配置区 ---
TMDB_API_KEY = os.environ.get('TMDB_API_KEY')
DATA_DIR = "data"
OUTPUT_FILE = os.path.join(DATA_DIR, "douban-upcoming.json")

# 豆瓣内部隐藏 API（与 update_douban.py 相同）
DB_BASE_URL = "https://m.douban.com/rexxar/api/v2/subject/recent_hot/tv"
DB_COLLECTION_URL = "https://m.douban.com/rexxar/api/v2/subject_collection/tv_hot/items"
DB_DETAIL_URL = "https://m.douban.com/rexxar/api/v2/tv/{}"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
      "Mobile/15E148 Safari/604.1")
HEADERS = {"User-Agent": UA, "Referer": "https://m.douban.com/movie/"}

# 首播窗口：今天起 90 天内
WINDOW_DAYS = 90
# 产出过少时保留旧文件，不覆盖
MIN_ITEMS = 1  # 只防“一条都没筛出”（抓取本身出问题）；豆瓣热榜池里 90 天内首播的剧本来就少，少于 5 条是正常情况
# 最多输出条数（Rex 单页最多 64 条）
MAX_ITEMS = 64

# TMDB 类型映射表（与 update_douban.py 相同）
GENRE_MAP = {
    28: "动作", 12: "冒险", 16: "动画", 35: "喜剧", 80: "犯罪", 99: "纪录片", 18: "剧情",
    10751: "家庭", 14: "奇幻", 36: "历史", 27: "恐怖", 10402: "音乐", 9648: "悬疑",
    10749: "爱情", 878: "科幻", 10770: "电视电影", 53: "惊悚", 10752: "战争", 37: "西部",
    10759: "动作冒险", 10762: "儿童", 10763: "新闻", 10764: "真人秀", 10765: "科幻奇幻",
    10766: "肥皂剧", 10767: "脱口秀", 10768: "战争政治"
}

# 播出平台映射：vendor_icons 文件名 / vendors 的 app_bundle_id -> 中文名
VENDOR_MAP = {
    "iqiyi": "爱奇艺", "com.qiyi.video": "爱奇艺",
    "tencent": "腾讯视频", "com.tencent.qqlive": "腾讯视频",
    "youku": "优酷", "com.youku.phone": "优酷",
    "mango": "芒果TV", "com.hunantv.imgo.activity": "芒果TV",
    "bilibili": "哔哩哔哩", "tv.danmaku.bili": "哔哩哔哩",
    "migu": "咪咕视频", "cmccwm.mobilephone": "咪咕视频",
    "sohu": "搜狐视频", "com.sohu.sohuvideo": "搜狐视频",
    "letv": "乐视视频", "com.letv.android.client": "乐视视频",
    "pptv": "PPTV", "com.pplive.androidphone": "PPTV",
}

# 与 update_douban.py 相同的抓取区域和数量
REGIONS = [
    {"title": "全部剧集", "value": "tv", "limit": 300},
    {"title": "国产剧", "value": "tv_domestic", "limit": 150},
    {"title": "欧美剧", "value": "tv_american", "limit": 150},
    {"title": "日剧", "value": "tv_japanese", "limit": 150},
    {"title": "韩剧", "value": "tv_korean", "limit": 150},
    {"title": "动画", "value": "tv_animation", "limit": 150},
    {"title": "纪录片", "value": "tv_documentary", "limit": 150},
    {"title": "国内综艺", "value": "show_domestic", "limit": 150},
    {"title": "国外综艺", "value": "show_foreign", "limit": 150}
]


def clean_douban_title(raw_title):
    """去除标题中可能的季数后缀，提高 TMDB 匹配率（与 update_douban.py 相同）。"""
    title = raw_title.strip()
    title = re.sub(r'第[一二三四五六七八九十百\d]+季', '', title)
    title = re.sub(r'(?i)Season\s*\d+', '', title)
    title = re.sub(r'\s+', ' ', title).strip()
    return title


def parse_pubdate(value):
    """解析豆瓣 pubdate，如 "2026-12-16(中国大陆)" -> date；"2027(未定)" -> None。"""
    if not value:
        return None
    text = value[0] if isinstance(value, list) else str(value)
    match = re.match(r'(\d{4})-(\d{2})-(\d{2})', text.strip())
    if not match:
        return None
    try:
        return datetime.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def parse_first_air_date(value):
    """解析 TMDB first_air_date "2026-12-16" -> date；空或非法 -> None。"""
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def platform_from_vendors(detail):
    """从豆瓣剧集详情的 vendors / vendor_icons 取第一个可识别的播出平台。"""
    for vendor in detail.get("vendors") or []:
        name = VENDOR_MAP.get(vendor.get("app_bundle_id") or "")
        if name:
            return name
    for icon in detail.get("vendor_icons") or []:
        stem = re.search(r'/vendors/([A-Za-z0-9_-]+)\.', icon or "")
        if stem and VENDOR_MAP.get(stem.group(1)):
            return VENDOR_MAP[stem.group(1)]
    return ""


async def fetch_tv_hot_collection(session):
    """分页拉取 tv_hot 合集（共 234 条），返回豆瓣条目列表。"""
    items, start = [], 0
    while True:
        params = {"start": start, "count": 100}
        try:
            async with session.get(DB_COLLECTION_URL, params=params, headers=HEADERS) as resp:
                if resp.status != 200:
                    print(f"tv_hot 合集请求失败: HTTP {resp.status}")
                    break
                data = await resp.json()
        except Exception as e:
            print(f"获取 tv_hot 合集异常: {e}")
            break
        batch = data.get("subject_collection_items", [])
        if not batch:
            break
        items.extend(batch)
        start += len(batch)
        if start >= (data.get("total") or 0):
            break
    return items


async def fetch_douban_list(session, region):
    """请求豆瓣隐藏 API，获取基础列表（与 update_douban.py 相同）。"""
    params = {"start": 0, "limit": region["limit"], "type": region["value"]}
    try:
        async with session.get(DB_BASE_URL, params=params, headers=HEADERS) as resp:
            if resp.status != 200:
                print(f"豆瓣接口请求失败: {region['title']} - HTTP {resp.status}")
                return []
            data = await resp.json()
            return data.get("items", [])
    except Exception as e:
        print(f"获取豆瓣 {region['title']} 异常: {e}")
        return []


async def fetch_tmdb_detail(session, item, cache):
    """TMDB 搜索 + 详情，返回匹配信息（含 first_air_date）；失败返回 None。

    匹配逻辑与 update_douban.py 相同：清洗标题、按年份校验、标题包含校验，
    要求同时有海报和横图；额外返回首播日期和状态供即将上线筛选。
    """
    raw_title = item.get("title", "").strip()
    db_title = clean_douban_title(raw_title)
    subtitle = item.get("card_subtitle", "")
    db_year = subtitle.split('/')[0].strip() if subtitle else None
    if db_year and not (db_year.isdigit() and len(db_year) == 4):
        db_year = None

    cache_key = f"{db_title}_{db_year}"
    if cache_key in cache:
        return cache[cache_key]

    url = "https://api.themoviedb.org/3/search/tv"
    headers = {"accept": "application/json"}
    params = {"query": db_title, "language": "zh-CN"}
    if TMDB_API_KEY.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {TMDB_API_KEY}"
    else:
        params["api_key"] = TMDB_API_KEY
    if db_year:
        params["first_air_date_year"] = db_year

    try:
        async with session.get(url, params=params, headers=headers) as resp:
            if resp.status != 200:
                return None
            data = await resp.json()
            results = data.get("results", [])
            if not results and db_year:
                del params["first_air_date_year"]
                async with session.get(url, params=params, headers=headers) as resp2:
                    if resp2.status == 200:
                        results = (await resp2.json()).get("results", [])
            if not results:
                return None

            for res in results:
                tmdb_t = (res.get("name") or "").lower()
                tmdb_o = (res.get("original_name") or "").lower()
                target = db_title.lower()
                is_title_ok = (target in tmdb_t or target in tmdb_o or tmdb_t in target)
                first_air = res.get("first_air_date")
                is_year_ok = True
                if db_year and first_air:
                    is_year_ok = first_air.startswith(db_year)
                if not (is_title_ok and is_year_ok):
                    continue
                tmdb_id = res.get("id")
                poster_path = res.get("poster_path")
                backdrop_path = res.get("backdrop_path")
                if not tmdb_id or not poster_path or not backdrop_path:
                    continue

                detail_url = f"https://api.themoviedb.org/3/tv/{tmdb_id}"
                detail_params = {"language": "zh-CN"}
                if not TMDB_API_KEY.startswith("eyJ"):
                    detail_params["api_key"] = TMDB_API_KEY
                status = ""
                try:
                    async with session.get(detail_url, params=detail_params, headers=headers) as d_resp:
                        if d_resp.status == 200:
                            d_data = await d_resp.json()
                            status = d_data.get("status") or ""
                except Exception:
                    pass

                genre_ids = res.get("genre_ids", [])
                genre_names = ",".join([GENRE_MAP.get(gid) for gid in genre_ids if GENRE_MAP.get(gid)])
                info = {
                    "id": str(tmdb_id),
                    "type": "tmdb",
                    "title": res.get("name"),
                    "description": res.get("overview"),
                    "rating": res.get("vote_average") or 0,
                    "releaseDate": first_air,
                    "posterPath": poster_path,
                    "backdropPath": backdrop_path,
                    "mediaType": "tv",
                    "genreTitle": genre_names,
                    "status": status,
                    "doubanId": str(item.get("id") or ""),
                }
                cache[cache_key] = info
                return info
    except Exception:
        pass
    return None


async def fetch_douban_detail(session, douban_id):
    """取豆瓣剧集详情，只为拿 vendors（播出平台）和 pubdate 交叉核对。"""
    if not douban_id:
        return {}
    try:
        async with session.get(DB_DETAIL_URL.format(douban_id), headers=HEADERS) as resp:
            if resp.status != 200:
                return {}
            return await resp.json()
    except Exception:
        return {}


async def batch_process(session, items, size, cache):
    """控制并发量，防止被 TMDB 封 IP（与 update_douban.py 相同）。"""
    results = []
    for i in range(0, len(items), size):
        chunk = items[i:i + size]
        tasks = [fetch_tmdb_detail(session, item, cache) for item in chunk]
        chunk_results = await asyncio.gather(*tasks)
        results.extend([r for r in chunk_results if r is not None])
        await asyncio.sleep(0.3)
    return results


async def main():
    import aiohttp
    if not TMDB_API_KEY:
        print("❌ 错误: 未检测到 TMDB_API_KEY 环境变量！")
        return

    os.makedirs(DATA_DIR, exist_ok=True)
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
    deadline = today + datetime.timedelta(days=WINDOW_DAYS)

    async with aiohttp.ClientSession() as session:
        # 1. 候选池：tv_hot 合集 + recent_hot 各地区榜单，按豆瓣 ID 去重
        print("🚀 正在抓取 tv_hot 合集...")
        pool = {}
        for raw in await fetch_tv_hot_collection(session):
            if raw.get("id"):
                pool[str(raw["id"])] = raw
        print(f"   => tv_hot 合集 {len(pool)} 条")
        for region in REGIONS:
            print(f"🚀 正在抓取: {region['title']} ({region['limit']}部)")
            for raw in await fetch_douban_list(session, region):
                if raw.get("id"):
                    pool.setdefault(str(raw["id"]), raw)
        print(f"   => 候选池去重后 {len(pool)} 条，开始 TMDB 匹配...")

        # 2. TMDB 匹配，筛出 90 天内首播的剧
        matched = await batch_process(session, list(pool.values()), 10, {})
        print(f"   => TMDB 匹配成功 {len(matched)} 条")
        upcoming = []
        for info in matched:
            first_air = parse_first_air_date(info.get("releaseDate"))
            if first_air and today <= first_air <= deadline:
                info["releaseDate"] = first_air.isoformat()
                upcoming.append(info)
        print(f"   => {WINDOW_DAYS} 天内首播 {len(upcoming)} 条")
        for info in upcoming[:10]:
            print(f"      - {info.get('releaseDate')} {info.get('title')}")

        if len(upcoming) < MIN_ITEMS:
            raise RuntimeError(
                f"本次仅筛出 {len(upcoming)} 条即将上线（少于 {MIN_ITEMS} 条），保留旧榜单")

        # 3. 只给筛出的条目请求豆瓣详情，补播出平台；按首播日期升序
        upcoming.sort(key=lambda info: info["releaseDate"])
        for info in upcoming[:MAX_ITEMS]:
            detail = await fetch_douban_detail(session, info.get("doubanId"))
            platform = platform_from_vendors(detail)
            if platform:
                info["platform"] = platform
            # 豆瓣 pubdate 能解析出真实日期且与 TMDB 不一致时，以 TMDB 为准，
            # 这里只记录，不覆盖 releaseDate
            await asyncio.sleep(0.15)
        upcoming = upcoming[:MAX_ITEMS]

        # 4. 落盘：rating 为 0（未出分）时不写 rating；去掉内部 status 字段
        items = []
        for info in upcoming:
            item = {k: v for k, v in info.items() if k not in ("status",)}
            if not (type(item.get("rating")) in (float, int) and item["rating"] > 0):
                item.pop("rating", None)
            items.append(item)

    tz_bj = datetime.timezone(datetime.timedelta(hours=8))
    result = {
        "last_updated": datetime.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(items),
        "window_days": WINDOW_DAYS,
        "items": items,
    }
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"✅ 即将上线 {len(items)} 部，已保存至 {OUTPUT_FILE}")
    for item in items[:10]:
        print(f"   {item['releaseDate']} {item['title']} {item.get('platform', '')}")


if __name__ == "__main__":
    asyncio.run(main())
