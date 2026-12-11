"""抓取豆瓣即将上线的剧，写入 data/douban-upcoming.json。

数据来源（实测 2026-12-11，纠正了第一版的错误结论）：
- 豆瓣确实有即将播出榜单，接口是 tv/coming_soon（不是 subject_collection，
  之前试的 tv_coming / tv_new / tv_upcoming 等合集名全是 404，找错了地方）：
  GET https://m.douban.com/rexxar/api/v2/tv/coming_soon?start=0&count=50
  total 392（与豆瓣 App“即将播出”页的“影视 392”一致），subjects 带
  pubdate（准确上线日期，如 ["2026-12-25(中国大陆)"]）、wish_count
  （想看人数，截图里的“3.2万人想看”）、is_released（均为 False）、
  type/subtype（剧为 tv）、genres、vendor_icons（播出平台图标）、
  card_subtitle、rating、year。默认按上线日期升序（12-12 在前）。
  输出字段：首播日期取 pubdate，wishCount 取 wish_count（热度排序用），
  region 取 pubdate 括号里的播出地区（如 "2026-12-25(美国)" -> "美国"，
  国家筛选 用），platform 取 subject 自带的 vendor_icons。
- TMDB 匹配（放宽版，2026-12-11）：年份只在代码里校验（首播年 ±2，
  季条目优先用季的 air_date ±1），不按年份过滤搜索（TMDB 的
  first_air_date_year 会漏掉新一季：剧集首播 2025、新一季 2026，
  搜 2026 搜不到它）；横图不再强制，只要海报（模块用海报兜底首张
  16:9 卡）；同名防串靠决定性类型（动画/纪录片）+ 年份 + 类型重合度
  打分择优；季条目输出标题保留豆瓣原标题（如 第三季）。
- 旧版错在用豆瓣热榜（tv_hot + recent_hot）当候选池：热榜全是已播的剧，
  再用 TMDB 首播日筛，90 天内只剩 2 部（且都是当天首播）。不要再用热榜。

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

# 豆瓣即将播出接口（App“即将播出”页同款数据源）
DB_COMING_URL = "https://m.douban.com/rexxar/api/v2/tv/coming_soon"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
      "Mobile/15E148 Safari/604.1")
HEADERS = {"User-Agent": UA, "Referer": "https://m.douban.com/movie/"}

# 首播窗口：今天起 90 天内
WINDOW_DAYS = 90
# 产出过少时保留旧文件，不覆盖
MIN_ITEMS = 1  # 只防“一条都没筛出”（抓取本身出问题）；少于 5 条也正常，照实写文件
# 最多输出条数（Rex 单页最多 64 条）
MAX_ITEMS = 64

# --- 清洗规则（2026-12-11，AI 漫剧泛滥后加）---
# 豆瓣即将播出榜单里混了大量抖音/红果的 AI 漫剧与竖屏短剧（如聚宝仙盆、
# 谁让这个文盲修仙的、万妖图录传），想看人数只有个位数到几十，TMDB 虽有
# 条目但没有任何资源站收录，Rex 打开是“未加载到相关资源”。清洗规则：
# 1. 去重：同一 TMDB ID 只留最早首播的一条（豆瓣常把同一部剧拆成
#    “季条目”和“系列条目”两个，如聚宝仙盆出现两次）。
# 2. 国产动画想看 < 50 的丢掉（AI 漫剧想看 2-43；雪中悍刀行 2891、
#    第一序列 1544 不受影响）。注意不是全榜想看 < 50 都丢——全榜丢会
#    砍掉 28/64 条，包括大师 第四季（10）、恋战（9）这类正常剧。
# 3. 国产高季数（>=10 季）且想看 < 200 的丢掉：抖音/红果的短剧靠高频
#    出季（第十二季、第十六季、第十八季）刷榜。平台字段没法用——豆瓣
#    vendor_icons 里根本没有抖音/红果（实测 378 条里只有 Netflix/
#    Amazon/NHK/BBC/腾讯/tvN/SBS/B站/HBO/优酷/爱奇艺/JTBC），且这些
#    AI 漫剧的 vendor_icons 是空的，只能用“高季数 + 低想看” proxy。
MIN_WISH_CN_ANIM = 50
MIN_SEASON_CHURN = 10
MAX_WISH_CHURN = 200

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

def clean_douban_title(raw_title):
    """去除标题中可能的季数后缀，提高 TMDB 匹配率（与 update_douban.py 相同）。"""
    title = raw_title.strip()
    title = re.sub(r'第[一二三四五六七八九十百\d]+季', '', title)
    title = re.sub(r'(?i)Season\s*\d+', '', title)
    title = re.sub(r'\s+', ' ', title).strip()
    return title


# 决定性类型：豆瓣带这个类型时，TMDB 候选必须带对应类型，否则是同名不同版本
# （如 雪中悍刀行 动画版 vs 电视剧版；动画=16，纪录片=99）
DECISIVE_GENRES = {"动画": 16, "动漫": 16, "纪录片": 99}
# 豆瓣类型名 -> TMDB genre id（GENRE_MAP 的反向）
DOUBAN_GENRE_TO_TMDB = {name: gid for gid, name in GENRE_MAP.items()}

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9}


def chinese_numeral_to_int(text):
    """中文数字转整数，只处理 1-99 的季数（十一、二十一、三十等）。"""
    text = (text or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if "十" in text:
        parts = text.split("十")
        tens = _CN_NUM.get(parts[0], 1) if parts[0] else 1
        ones = _CN_NUM.get(parts[1], 0) if len(parts) > 1 and parts[1] else 0
        return tens * 10 + ones
    if len(text) == 1:
        return _CN_NUM.get(text)
    return None


def extract_season(raw_title):
    """从标题提取季数，如“匹兹堡医护前线 第三季”-> 3；没有季数 -> None。"""
    match = re.search(r'第([一二三四五六七八九十百\d]+)季', raw_title or "")
    if match:
        num = chinese_numeral_to_int(match.group(1))
        if num:
            return num
    match = re.search(r'(?i)Season\s*(\d+)', raw_title or "")
    if match:
        return int(match.group(1))
    return None


def decisive_genre_ok(douban_genres, tmdb_genre_ids):
    """同名防串：豆瓣带 动画/纪录片 时，TMDB 候选必须带对应类型。"""
    tmdb_ids = set(tmdb_genre_ids or [])
    for name, gid in DECISIVE_GENRES.items():
        if name in (douban_genres or []) and gid not in tmdb_ids:
            return False
    return True


def genre_overlap(douban_genres, tmdb_genre_ids):
    """豆瓣类型与 TMDB 类型的重合数（用于同名多候选时择优）。"""
    tmdb_ids = set(tmdb_genre_ids or [])
    return sum(1 for name in (douban_genres or [])
               if DOUBAN_GENRE_TO_TMDB.get(name) in tmdb_ids)


def year_diff(first_air, db_year):
    """TMDB 首播年与豆瓣年的差值绝对值；任一缺失 -> None（不做年份判断）。"""
    if not first_air or not db_year:
        return None
    try:
        return abs(int(str(first_air)[:4]) - int(db_year))
    except ValueError:
        return None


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


def title_match(db_title, tmdb_name):
    """标题是否匹配：相等算匹配；一长一短时，短的至少 4 字且是长的子串才算。

    短标题不能只靠包含匹配，否则“大师”会匹配到“我不是大师”。
    返回 (是否匹配, 是否精确相等)。
    """
    if not db_title or not tmdb_name:
        return (False, False)
    if db_title == tmdb_name:
        return (True, True)
    shorter, longer = (db_title, tmdb_name) if len(db_title) < len(tmdb_name) else (tmdb_name, db_title)
    if len(shorter) >= 4 and shorter in longer:
        return (True, False)
    return (False, False)


# 播出地区 -> TMDB origin_country 代码（同名防串：国外剧不能匹配到中国剧）
COUNTRY_MAP = {
    "中国大陆": {"CN"}, "中国香港": {"HK"}, "中国台湾": {"TW"}, "中国": {"CN", "HK", "TW"},
    "美国": {"US"}, "英国": {"GB"}, "日本": {"JP"}, "韩国": {"KR"},
    "法国": {"FR"}, "德国": {"DE"}, "加拿大": {"CA"}, "澳大利亚": {"AU"},
    "西班牙": {"ES"}, "意大利": {"IT"}, "俄罗斯": {"RU"}, "印度": {"IN"},
    "泰国": {"TH"}, "新加坡": {"SG"}, "希腊": {"GR"}, "爱尔兰": {"IE"},
    "荷兰": {"NL"}, "瑞典": {"SE"}, "挪威": {"NO"}, "丹麦": {"DK"},
    "芬兰": {"FI"}, "比利时": {"BE"}, "瑞士": {"CH"}, "奥地利": {"AT"},
    "葡萄牙": {"PT"}, "土耳其": {"TR"}, "巴西": {"BR"}, "墨西哥": {"MX"},
    "阿根廷": {"AR"}, "新西兰": {"NZ"}, "南非": {"ZA"}, "以色列": {"IL"},
    "波兰": {"PL"}, "捷克": {"CZ"}, "匈牙利": {"HU"}, "乌克兰": {"UA"},
    "越南": {"VN"}, "菲律宾": {"PH"}, "印度尼西亚": {"ID"}, "马来西亚": {"MY"},
}


def region_country_codes(region):
    """播出地区 -> TMDB 国家代码集合；地区不明或不在表里 -> None（不做国家判断）。

    取最长的匹配键，如“中国大陆”取 {"CN"} 而不是“中国”的 {"CN","HK","TW"}，
    “韩国网络”取 {"KR"}。
    """
    text = (region or "").strip()
    if not text:
        return None
    best = None
    for name, codes in COUNTRY_MAP.items():
        if name in text and (best is None or len(name) > len(best[0])):
            best = (name, codes)
    return set(best[1]) if best else None


def country_ok(douban_region, tmdb_origin_country):
    """国家防串：豆瓣地区能对应到国家代码、且 TMDB 给了 origin_country 时，
    必须有重合（如希腊 -> GR，中国剧 CN 不能匹配到希腊剧）。任一不明时不卡。"""
    want = region_country_codes(douban_region)
    have = set(tmdb_origin_country or [])
    if want is None or not have:
        return True
    return bool(want & have)


def parse_region(value):
    """从豆瓣 pubdate 取播出地区，如 "2026-12-25(美国)" -> "美国"；
    "2026-12-12(韩国网络)" -> "韩国网络"；没有括号 -> ""。"""
    if not value:
        return ""
    text = value[0] if isinstance(value, list) else str(value)
    match = re.search(r'\(([^)]+)\)', text.strip())
    return match.group(1).strip() if match else ""


def drop_reason(info, raw, seen_ids):
    """清洗：返回丢弃原因，None 表示保留。
    info 是 TMDB 匹配结果（含 id/genreTitle），raw 是豆瓣 subject。"""
    tmdb_id = str(info.get("id") or "")
    if tmdb_id and tmdb_id in seen_ids:
        return f"去重：TMDB {tmdb_id} 已收录"
    wish = raw.get("wish_count")
    wish = int(wish) if type(wish) in (int, float) else 0
    region = parse_region(raw.get("pubdate"))
    genres = str(info.get("genreTitle") or "")
    if region == "中国大陆" and "动画" in genres and wish < MIN_WISH_CN_ANIM:
        return f"国产动画想看 {wish} < {MIN_WISH_CN_ANIM}"
    season = extract_season(raw.get("title"))
    if (region == "中国大陆" and season is not None
            and season >= MIN_SEASON_CHURN and wish < MAX_WISH_CHURN):
        return f"国产高季数 第{season}季 想看 {wish} < {MAX_WISH_CHURN}"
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


async def fetch_coming_soon(session):
    """分页拉取 tv/coming_soon（App“即将播出”页的数据源，共 392 条）。

    每页最多 50 条；subjects 默认按上线日期升序。返回豆瓣条目列表。
    """
    items, start = [], 0
    while True:
        params = {"start": start, "count": 50}
        try:
            async with session.get(DB_COMING_URL, params=params, headers=HEADERS) as resp:
                if resp.status != 200:
                    print(f"即将播出接口请求失败: HTTP {resp.status}")
                    break
                data = await resp.json()
        except Exception as e:
            print(f"获取即将播出列表异常: {e}")
            break
        batch = data.get("subjects", [])
        if not batch:
            break
        items.extend(batch)
        start += len(batch)
        if start >= (data.get("total") or 0):
            break
    return items


# TMDB 手动纠正：豆瓣 ID -> TMDB ID。
# 用于标题完全对不上的硬案子（如“大师 第四季”是希腊剧 Maestro in Blue，
# TMDB 中文名叫“蓝色音乐节”，标题搜不到，只能人工指定）。
# 发现新的错配时，在这里加一行：豆瓣 ID 从 coming_soon 条目的 id 取，
# TMDB ID 从 themoviedb.org/tv/<id>-<slug> 的链接里取。
TMDB_OVERRIDES = {
    "38197255": 209504,  # 大师 第四季 -> Maestro in Blue（蓝色音乐节）
}


async def fetch_tmdb_by_id(session, tmdb_id, headers):
    """按 TMDB ID 直接取剧集详情（手动纠正用），返回详情字典；失败 -> None。"""
    url = f"https://api.themoviedb.org/3/tv/{tmdb_id}"
    params = {"language": "zh-CN"}
    if TMDB_API_KEY.startswith("eyJ"):
        headers = dict(headers)
        headers["Authorization"] = f"Bearer {TMDB_API_KEY}"
    else:
        params["api_key"] = TMDB_API_KEY
    try:
        async with session.get(url, params=params, headers=headers) as resp:
            if resp.status != 200:
                return None
            return await resp.json()
    except Exception:
        return None


async def fetch_tmdb_season_air_date(session, tmdb_id, season, headers):
    """取 TMDB 某季的 air_date（如 "2026-01-09"）；季不存在或无日期 -> None。"""
    url = f"https://api.themoviedb.org/3/tv/{tmdb_id}/season/{season}"
    params = {"language": "zh-CN"}
    if not TMDB_API_KEY.startswith("eyJ"):
        params["api_key"] = TMDB_API_KEY
    try:
        async with session.get(url, params=params, headers=headers) as resp:
            if resp.status != 200:
                return None
            return (await resp.json()).get("air_date")
    except Exception:
        return None


def search_queries(db_title):
    """TMDB 搜索用的标题候选：先用全名，搜不到再用截短名。

    豆瓣标题常带副标题（如“哈利·波特与魔法石”），而 TMDB 剧集名只有
    主标题（“哈利·波特”），全名搜不到时截到第一个“与/之/：”再试。
    """
    queries = [db_title]
    for sep in ("与", "之", "：", ":"):
        if sep in db_title:
            short = db_title.split(sep, 1)[0].strip(" ：:·")
            if len(short) >= 2 and short != db_title and short not in queries:
                queries.append(short)
    return queries


async def _search_tmdb_candidates(session, item, db_title, season, db_year,
                                  douban_genres, query, headers):
    """用一个标题搜 TMDB，返回最佳匹配；没有通过的候选 -> None。

    候选必须通过：标题（相等，或一长一短且短的 >= 4 字）、带海报、
    决定性类型（动画/纪录片）一致、国家一致（豆瓣地区能对应到国家代码
    且 TMDB 给了 origin_country 时，如希腊 -> GR）、年份（非季条目
    剧集首播年 ±2；季条目优先用季 air_date ±1，季接口拿不到时不硬卡
    剧集首播年——老剧新一季首播年差得远，如大师 2022 首播、第四季 2026）。
    通过的候选按标题精确度、年份、类型重合度、国家打分取最高分，
    最高分 < 4 时宁可不要（不硬匹配），避免串到同名错剧。
    """
    url = "https://api.themoviedb.org/3/search/tv"
    params = {"query": query, "language": "zh-CN"}
    if TMDB_API_KEY.startswith("eyJ"):
        headers = dict(headers)
        headers["Authorization"] = f"Bearer {TMDB_API_KEY}"
    else:
        params["api_key"] = TMDB_API_KEY

    region = parse_region(item.get("pubdate"))
    want_codes = region_country_codes(region)
    best = None
    try:
        async with session.get(url, params=params, headers=headers) as resp:
            if resp.status != 200:
                return None
            results = (await resp.json()).get("results", [])
            if not results:
                return None

            for res in results:
                tmdb_t = (res.get("name") or "").lower()
                tmdb_o = (res.get("original_name") or "").lower()
                target = db_title.lower()
                ok_name, exact_name = title_match(target, tmdb_t)
                ok_orig, exact_orig = title_match(target, tmdb_o)
                title_ok = ok_name or ok_orig
                title_exact = exact_name or exact_orig
                if not title_ok:
                    continue
                tmdb_id = res.get("id")
                poster_path = res.get("poster_path")
                if not tmdb_id or not poster_path:
                    continue
                genre_ids = res.get("genre_ids", [])
                if not decisive_genre_ok(douban_genres, genre_ids):
                    continue
                origin = res.get("origin_country") or []
                if want_codes is not None and origin and not (want_codes & set(origin)):
                    continue

                # 年份校验：季条目优先用季的 air_date
                first_air = res.get("first_air_date")
                diff = year_diff(first_air, db_year)
                if season is not None:
                    season_air = await fetch_tmdb_season_air_date(session, tmdb_id, season, headers)
                    if season_air:
                        diff = year_diff(season_air, db_year)
                        if diff is not None and diff > 1:
                            continue
                    # 季接口拿不到时，不用剧集首播年硬卡；靠标题+国家+类型打分兜底
                elif diff is not None and diff > 2:
                    continue

                score = 0
                score += 2 if title_exact else 1
                if diff == 0:
                    score += 2
                elif diff == 1:
                    score += 1
                if any(name in douban_genres for name in DECISIVE_GENRES):
                    score += 2
                score += min(genre_overlap(douban_genres, genre_ids), 2)
                if want_codes is not None and origin and (want_codes & set(origin)):
                    score += 1
                votes = res.get("vote_count") or 0
                if best is None or (score, votes) > (best[0], best[1]):
                    best = (score, votes, res)

            if best is None or best[0] < 4:
                return None
            res = best[2]
            genre_ids = res.get("genre_ids", [])
            genre_names = ",".join([GENRE_MAP.get(gid) for gid in genre_ids if GENRE_MAP.get(gid)])
            info = {
                "id": str(res.get("id")),
                "type": "tmdb",
                "title": item.get("title", "").strip() if season is not None else res.get("name"),
                "description": res.get("overview"),
                "rating": res.get("vote_average") or 0,
                "releaseDate": res.get("first_air_date"),
                "posterPath": res.get("poster_path"),
                "mediaType": "tv",
                "genreTitle": genre_names,
                "doubanId": str(item.get("id") or ""),
            }
            if res.get("backdrop_path"):
                info["backdropPath"] = res.get("backdrop_path")
            return info
    except Exception:
        pass
    return None


async def fetch_tmdb_detail(session, item, cache):
    """TMDB 搜索，返回最佳匹配；失败返回 None。

    放宽后的匹配规则（2026-12-11）：
    - 不再按年份过滤搜索（TMDB 的 first_air_date_year 会漏掉新一季：
      剧集首播 2025、新一季 2026，搜 2026 搜不到它），年份只在代码里校验。
    - 年份：非季条目要求 TMDB 首播年与豆瓣播出年相差 <= 2（如哈利·波特
      豆瓣 2026、TMDB 2027）；季条目（如 第三季）优先用 TMDB 季接口的
      air_date 校验（±1），季接口拿不到时不用剧集首播年硬卡（老剧新一季
      首播年差得远，如大师 2022 首播、第四季 2026），靠标题+国家+类型打分兜底。
    - 横图不再强制：只要海报，没有横图的条目也保留（模块用海报兜底首张 16:9 卡）。
    - 同名防串：短标题不能只靠包含匹配（“大师”不能匹配“我不是大师”，
      短的至少 4 字才算子串匹配）；豆瓣带 动画/纪录片 时 TMDB 必须带
      对应类型（雪中悍刀行动画版不能串到电视剧版）；国家必须一致
      （豆瓣地区 希腊 -> TMDB origin_country GR，中国剧 CN 不能匹配到希腊剧）；
      多个同名候选时按标题精确度、年份、类型重合度、国家打分取最高分，
      最高分 < 4 时宁可不要，不硬匹配。
    - 标题带副标题时（如“哈利·波特与魔法石”），全名搜不到就用截短名
      （“哈利·波特”）再搜一次。
    - 标题完全对不上的硬案子走 TMDB_OVERRIDES 人工指定（如“大师 第四季”
      是希腊剧 Maestro in Blue，TMDB 中文名叫“蓝色音乐节”，标题搜不到）。
    - 季条目输出标题保留豆瓣原标题（如“匹兹堡医护前线 第三季”），
      TMDB 只提供剧集本体信息。
    """
    raw_title = item.get("title", "").strip()
    db_title = clean_douban_title(raw_title)
    season = extract_season(raw_title)

    headers = {"accept": "application/json"}
    douban_id = str(item.get("id") or "")
    # 手动纠正优先：豆瓣 ID 在 TMDB_OVERRIDES 里时，直接按 TMDB ID 取详情，
    # 不走标题搜索（标题完全对不上的硬案子只能人工指定）。
    if douban_id in TMDB_OVERRIDES:
        detail = await fetch_tmdb_by_id(session, TMDB_OVERRIDES[douban_id], headers)
        if detail and detail.get("poster_path"):
            genre_ids = [g.get("id") for g in detail.get("genres", []) if g.get("id")]
            genre_names = ",".join([GENRE_MAP.get(gid) for gid in genre_ids if GENRE_MAP.get(gid)])
            info = {
                "id": str(detail.get("id")),
                "type": "tmdb",
                "title": raw_title if season is not None else detail.get("name"),
                "description": detail.get("overview"),
                "rating": detail.get("vote_average") or 0,
                "releaseDate": detail.get("first_air_date"),
                "posterPath": detail.get("poster_path"),
                "mediaType": "tv",
                "genreTitle": genre_names,
                "doubanId": douban_id,
            }
            if detail.get("backdrop_path"):
                info["backdropPath"] = detail.get("backdrop_path")
            return info
        return None

    # 播出年：优先用 pubdate 的年份（就是上线那年），再用 year 字段、card_subtitle
    pub = parse_pubdate(item.get("pubdate"))
    db_year = str(pub.year) if pub else None
    if not db_year:
        db_year = str(item.get("year") or "").strip() or None
        if not (db_year and db_year.isdigit() and len(db_year) == 4):
            subtitle = item.get("card_subtitle", "")
            db_year = subtitle.split('/')[0].strip() if subtitle else None
            if not (db_year and db_year.isdigit() and len(db_year) == 4):
                db_year = None

    cache_key = f"{db_title}_{db_year}_{season}"
    if cache_key in cache:
        return cache[cache_key]

    douban_genres = item.get("genres") or []
    for query in search_queries(db_title):
        info = await _search_tmdb_candidates(
            session, item, db_title, season, db_year, douban_genres, query, headers)
        if info is not None:
            cache[cache_key] = info
            return info
    return None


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
        # 1. 直接拉豆瓣“即将播出”榜单（App 同款数据源），只留剧集、未播出、
        #    pubdate 能解析出真实日期且在今天起 90 天内的条目
        print("🚀 正在抓取豆瓣即将播出榜单...")
        subjects = await fetch_coming_soon(session)
        print(f"   => 即将播出共 {len(subjects)} 条")
        pool = {}
        for raw in subjects:
            if raw.get("type") != "tv":
                continue
            if raw.get("is_released"):
                continue
            pub = parse_pubdate(raw.get("pubdate"))
            if not pub or not (today <= pub <= deadline):
                continue
            if raw.get("id"):
                pool[str(raw["id"])] = (raw, pub)
        print(f"   => 剧集且 {WINDOW_DAYS} 天内首播 {len(pool)} 条，开始 TMDB 匹配...")

        # 2. TMDB 匹配，补 tmdbId、海报和横图；首播日期以豆瓣 pubdate 为准
        matched = await batch_process(session, [raw for raw, _ in pool.values()], 10, {})
        print(f"   => TMDB 匹配成功 {len(matched)} 条")
        upcoming = []
        seen_ids = set()
        dropped = []
        for info in matched:
            raw, pub = pool[info["doubanId"]]
            info["releaseDate"] = pub.isoformat()
            platform = platform_from_vendors(raw)
            if platform:
                info["platform"] = platform
            region = parse_region(raw.get("pubdate"))
            if region:
                info["region"] = region
            wish = raw.get("wish_count")
            if type(wish) in (int, float) and wish > 0:
                info["wishCount"] = int(wish)
            reason = drop_reason(info, raw, seen_ids)
            if reason:
                dropped.append((info.get("title"), reason))
                continue
            seen_ids.add(str(info.get("id") or ""))
            upcoming.append(info)
        if dropped:
            print(f"   => 清洗掉 {len(dropped)} 条：")
            for title, reason in dropped:
                print(f"      - {title}（{reason}）")
        upcoming.sort(key=lambda info: info["releaseDate"])
        print(f"   => {WINDOW_DAYS} 天内首播 {len(upcoming)} 条")
        for info in upcoming[:10]:
            print(f"      - {info.get('releaseDate')} {info.get('title')} "
                  f"{info.get('platform', '')} {info.get('wishCount', '')}人想看")

        if len(upcoming) < MIN_ITEMS:
            raise RuntimeError(
                f"本次仅筛出 {len(upcoming)} 条即将上线（少于 {MIN_ITEMS} 条），保留旧榜单")

        upcoming = upcoming[:MAX_ITEMS]

        # 3. 落盘：rating 为 0（未出分）时不写 rating；没有横图的条目不写
        #    backdropPath（模块用海报兜底首张 16:9 卡）
        items = []
        for info in upcoming:
            item = dict(info)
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
