"""update_douban_upcoming.py 的纯函数单元测试，不发网。

用法：
    python tests/test_douban_upcoming.py
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from update_douban_upcoming import (  # noqa: E402
    VENDOR_MAP,
    chinese_numeral_to_int,
    country_ok,
    decisive_genre_ok,
    drop_reason,
    extract_season,
    fetch_tmdb_detail,
    genre_overlap,
    parse_first_air_date,
    parse_pubdate,
    parse_region,
    platform_from_vendors,
    region_country_codes,
    search_queries,
    title_match,
    year_diff,
)


def test_parse_pubdate():
    assert parse_pubdate(["2026-12-16(中国大陆)"]) == datetime.date(2026, 12, 16)
    assert parse_pubdate(["2027(未定)"]) is None
    assert parse_pubdate([]) is None
    assert parse_pubdate(None) is None
    assert parse_pubdate("2026-02-30(中国大陆)") is None  # 非法日期
    print("parse_pubdate OK")


def test_title_match():
    # 短标题不能只靠包含匹配：“大师”不能匹配“我不是大师”
    assert title_match("大师", "我不是大师") == (False, False)
    assert title_match("大师", "大师") == (True, True)
    # 豆瓣标题带副标题时，TMDB 名是其中一部分（短的 >= 4 字才算）
    assert title_match("哈利·波特与魔法石", "哈利·波特") == (True, False)
    assert title_match("大唐憨婿之我姐姐是太子妃", "大唐憨婿") == (True, False)
    assert title_match("雪中悍刀行", "雪中悍刀行") == (True, True)
    assert title_match("雪中悍刀行", "庆余年") == (False, False)
    print("title_match OK")


def test_country_ok():
    assert region_country_codes("希腊") == {"GR"}
    assert region_country_codes("中国大陆") == {"CN"}
    assert region_country_codes("中国香港") == {"HK"}
    assert region_country_codes("韩国网络") == {"KR"}
    assert region_country_codes("法国网络") == {"FR"}
    assert region_country_codes("") is None
    assert region_country_codes("火星") is None
    # 希腊剧必须匹配到 GR，不能匹配到中国剧 CN
    assert country_ok("希腊", ["GR"]) is True
    assert country_ok("希腊", ["CN"]) is False
    assert country_ok("中国大陆", ["CN"]) is True
    assert country_ok("中国大陆", ["HK"]) is False
    assert country_ok("美国", ["US", "GB"]) is True
    # 任一不明时不卡
    assert country_ok("", ["CN"]) is True
    assert country_ok("希腊", []) is True
    assert country_ok("火星", ["CN"]) is True
    print("country_ok OK")


def test_parse_region():
    assert parse_region(["2026-12-25(美国)"]) == "美国"
    assert parse_region(["2026-12-12(韩国网络)"]) == "韩国网络"
    assert parse_region(["2026-12-16(中国大陆)"]) == "中国大陆"
    assert parse_region(["2026-12-17(日本)"]) == "日本"
    assert parse_region(["2026-12-25"]) == ""
    assert parse_region([]) == ""
    assert parse_region(None) == ""
    print("parse_region OK")


def test_parse_first_air_date():
    assert parse_first_air_date("2026-12-16") == datetime.date(2026, 12, 16)
    assert parse_first_air_date("") is None
    assert parse_first_air_date(None) is None
    assert parse_first_air_date("not-a-date") is None
    print("parse_first_air_date OK")


def test_platform_from_vendors():
    # vendors 的 app_bundle_id 优先
    detail = {"vendors": [{"app_bundle_id": "com.qiyi.video"}],
              "vendor_icons": ["https://img9.doubanio.com/f/frodo/xxx/pics/vendors/tencent.png"]}
    assert platform_from_vendors(detail) == "爱奇艺"
    # 没有 vendors 时用 vendor_icons 文件名
    detail = {"vendors": [],
              "vendor_icons": ["https://img9.doubanio.com/f/frodo/xxx/pics/vendors/tencent.png"]}
    assert platform_from_vendors(detail) == "腾讯视频"
    # 都没有或识别不出时返回空字符串，不编造
    assert platform_from_vendors({"vendors": [], "vendor_icons": []}) == ""
    assert platform_from_vendors({"vendors": [{"app_bundle_id": "com.unknown.app"}],
                                  "vendor_icons": []}) == ""
    # 映射表本身覆盖常见平台
    assert VENDOR_MAP["youku"] == "优酷"
    assert VENDOR_MAP["mango"] == "芒果TV"
    assert VENDOR_MAP["bilibili"] == "哔哩哔哩"
    print("platform_from_vendors OK")


def test_upcoming_window():
    """90 天窗口筛选：今天和 90 天内算即将上线，昨天和 91 天后不算。"""
    today = datetime.date(2026, 12, 11)
    deadline = today + datetime.timedelta(days=90)

    def is_upcoming(first_air):
        d = parse_first_air_date(first_air)
        return bool(d and today <= d <= deadline)

    assert is_upcoming("2026-12-11") is True   # 今天上线
    assert is_upcoming("2026-12-12") is True   # 明天
    assert is_upcoming("2027-03-11") is True   # 正好 90 天
    assert is_upcoming("2026-12-10") is False  # 已播出
    assert is_upcoming("2027-03-12") is False  # 超出窗口
    assert is_upcoming("") is False
    print("upcoming_window OK")


def test_chinese_numeral_to_int():
    assert chinese_numeral_to_int("三") == 3
    assert chinese_numeral_to_int("十") == 10
    assert chinese_numeral_to_int("十一") == 11
    assert chinese_numeral_to_int("二十") == 20
    assert chinese_numeral_to_int("二十一") == 21
    assert chinese_numeral_to_int("18") == 18
    assert chinese_numeral_to_int("") is None
    print("chinese_numeral_to_int OK")


def test_extract_season():
    assert extract_season("匹兹堡医护前线 第三季") == 3
    assert extract_season("聚宝仙盆之杂灵根才是真BOSS 第十八季") == 18
    assert extract_season("某某 第十一季") == 11
    assert extract_season("Show Season 2") == 2
    assert extract_season("雪中悍刀行") is None
    assert extract_season("哈利·波特与魔法石") is None
    print("extract_season OK")


def test_decisive_genre_ok():
    # 动画版：TMDB 带 16 才算对
    assert decisive_genre_ok(["动画", "剧情"], [16, 18]) is True
    # 电视剧版没有 16：同名动画不能串到它
    assert decisive_genre_ok(["动画", "剧情"], [18, 10759]) is False
    assert decisive_genre_ok(["纪录片"], [99]) is True
    assert decisive_genre_ok(["纪录片"], [18]) is False
    # 非决定性类型不卡
    assert decisive_genre_ok(["剧情"], [18]) is True
    assert decisive_genre_ok([], [18]) is True
    print("decisive_genre_ok OK")


def test_genre_overlap():
    assert genre_overlap(["动画", "剧情"], [16, 18]) == 2
    assert genre_overlap(["剧情", "武侠"], [18]) == 1
    assert genre_overlap(["剧情"], [16]) == 0
    assert genre_overlap([], [16, 18]) == 0
    print("genre_overlap OK")


def test_search_queries():
    assert search_queries("哈利·波特与魔法石") == ["哈利·波特与魔法石", "哈利·波特"]
    assert search_queries("大唐憨婿之我姐姐是太子妃") == ["大唐憨婿之我姐姐是太子妃", "大唐憨婿"]
    assert search_queries("大卫·莱特曼：下位来宾无人不知") == ["大卫·莱特曼：下位来宾无人不知", "大卫·莱特曼"]
    assert search_queries("雪中悍刀行") == ["雪中悍刀行"]
    print("search_queries OK")


def test_year_diff():
    assert year_diff("2027-01-05", "2026") == 1
    assert year_diff("2021-12-15", "2026") == 5
    assert year_diff("2026-12-25", "2026") == 0
    assert year_diff(None, "2026") is None
    assert year_diff("2026-12-25", None) is None
    print("year_diff OK")


class _FakeResp:
    """模拟 aiohttp 响应：async with + .status + .json()。"""

    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self):
        return self._payload


class _FakeSession:
    """按 URL 关键字或函数返回预设 TMDB 数据，不发网。

    routes 是 (matcher, payload)；matcher 是 str（URL 包含）或
    函数 (url, params) -> bool。
    """

    def __init__(self, routes):
        self.routes = routes

    def get(self, url, params=None, headers=None):
        params = params or {}
        for matcher, payload in self.routes:
            if callable(matcher):
                if matcher(url, params):
                    return _FakeResp(200, payload)
            elif matcher in url:
                return _FakeResp(200, payload)
        return _FakeResp(404, {})


async def _run_match_cases():
    import update_douban_upcoming as m
    m.TMDB_API_KEY = "dummy"

    # 1) 雪中悍刀行：搜索先返回电视剧版（2021、无 16、高人气），后返回动画版
    #    （2026、有 16、无横图）——必须选中动画版，且不写 backdropPath。
    xue = {"id": 1, "title": "雪中悍刀行", "pubdate": ["2026-12-17(中国大陆)"],
           "genres": ["动画", "剧情", "武侠"], "year": "2026"}
    drama = {"id": 130220, "name": "雪中悍刀行", "original_name": "雪中悍刀行",
             "first_air_date": "2021-12-15", "genre_ids": [18, 10759],
             "poster_path": "/drama.jpg", "backdrop_path": "/drama_bg.jpg",
             "vote_average": 8.0, "vote_count": 500, "overview": "电视剧版"}
    anime = {"id": 297921, "name": "雪中悍刀行", "original_name": "雪中悍刀行",
             "first_air_date": "2026-12-17", "genre_ids": [16, 18],
             "poster_path": "/anime.jpg", "backdrop_path": None,
             "vote_average": 0, "vote_count": 10, "overview": "动画版"}
    session = _FakeSession([("search/tv", {"results": [drama, anime]})])
    info = await fetch_tmdb_detail(session, xue, {})
    assert info is not None, "雪中悍刀行应匹配到动画版"
    assert info["id"] == "297921", f"串到电视剧版了：{info['id']}"
    assert "backdropPath" not in info, "无横图的条目不应写 backdropPath"
    assert info["posterPath"] == "/anime.jpg"

    # 2) 哈利·波特：豆瓣 2026、TMDB 2027（差 1 年），放宽后必须匹配上。
    harry = {"id": 2, "title": "哈利·波特与魔法石", "pubdate": ["2026-12-25(美国)"],
             "genres": ["剧情", "奇幻"], "year": "2026"}
    hp = {"id": 123456, "name": "哈利·波特", "original_name": "Harry Potter",
          "first_air_date": "2027-01-01", "genre_ids": [18, 14],
          "poster_path": "/hp.jpg", "backdrop_path": "/hp_bg.jpg",
          "vote_average": 0, "vote_count": 100, "overview": ""}
    session = _FakeSession([("search/tv", {"results": [hp]})])
    info = await fetch_tmdb_detail(session, harry, {})
    assert info is not None, "哈利·波特（差 1 年）应匹配上"
    assert info["id"] == "123456"

    # 3) 匹兹堡医护前线 第三季：剧集首播 2025、季 air_date 2026，
    #    必须用季接口校验并保留豆瓣原标题。
    pitt = {"id": 3, "title": "匹兹堡医护前线 第三季", "pubdate": ["2026-07-09(美国)"],
            "genres": ["剧情"], "year": "2026"}
    series = {"id": 999, "name": "匹兹堡医护前线", "original_name": "The Pitt",
              "first_air_date": "2025-01-09", "genre_ids": [18],
              "poster_path": "/pitt.jpg", "backdrop_path": "/pitt_bg.jpg",
              "vote_average": 8.5, "vote_count": 200, "overview": ""}
    session = _FakeSession([
        ("search/tv", {"results": [series]}),
        ("/season/3", {"air_date": "2026-07-09"}),
    ])
    info = await fetch_tmdb_detail(session, pitt, {})
    assert info is not None, "匹兹堡医护前线 第三季应匹配上"
    assert info["id"] == "999"
    assert info["title"] == "匹兹堡医护前线 第三季"

    # 4) 季接口拿不到（TMDB 还没录入该季）时，回退到剧集首播年 ±2。
    session = _FakeSession([("search/tv", {"results": [series]})])
    info = await fetch_tmdb_detail(session, pitt, {})
    assert info is not None, "季接口 404 时应回退到剧集首播年校验"
    assert info["id"] == "999"

    # 5) 同名电视剧版（2021）与动画（2026）只差年份不够：年份差 5 年必须拒绝。
    old = {"id": 4, "title": "雪中悍刀行", "pubdate": ["2026-12-17(中国大陆)"],
           "genres": ["剧情"], "year": "2026"}
    session = _FakeSession([("search/tv", {"results": [drama]})])
    info = await fetch_tmdb_detail(session, old, {})
    assert info is None, "只有 2021 年电视剧版时不应硬匹配"

    # 6) 哈利·波特：全名“哈利·波特与魔法石”搜不到结果时，
    #    用截短名“哈利·波特”再搜一次，必须找到。
    session = _FakeSession([
        (lambda u, p: "search/tv" in u and p.get("query") == "哈利·波特与魔法石",
         {"results": []}),
        (lambda u, p: "search/tv" in u and p.get("query") == "哈利·波特",
         {"results": [hp]}),
    ])
    info = await fetch_tmdb_detail(session, harry, {})
    assert info is not None, "截短名重试应找到哈利·波特"
    assert info["id"] == "123456"

    # 7) 大师 第四季：希腊剧（Maestro in Blue），不能匹配到中国剧“我不是大师”。
    #    正确项剧集首播 2022、第四季 2026，季接口拿不到（TMDB 还没录入该季），
    #    不能用剧集首播年硬卡；错项标题只是包含“大师”（2 字）、国家是中国。
    dashi = {"id": 5, "title": "大师 第四季", "pubdate": ["2026-12-18(希腊)"],
             "genres": ["剧情", "爱情", "犯罪"], "year": "2026"}
    wbsd = {"id": 289078, "name": "我不是大师", "original_name": "Wo Bu Shi Da Shi",
            "first_air_date": "2026-06-01", "genre_ids": [18, 9648],
            "origin_country": ["CN"],
            "poster_path": "/wbsd.jpg", "backdrop_path": "/wbsd_bg.jpg",
            "vote_average": 7.0, "vote_count": 800, "overview": "中国剧"}
    maestro = {"id": 194764, "name": "大师", "original_name": "Maestro in Blue",
               "first_air_date": "2022-10-13", "genre_ids": [18, 10749, 80],
               "origin_country": ["GR"],
               "poster_path": "/maestro.jpg", "backdrop_path": "/maestro_bg.jpg",
               "vote_average": 8.0, "vote_count": 500, "overview": "希腊剧"}
    session = _FakeSession([("search/tv", {"results": [wbsd, maestro]})])
    info = await fetch_tmdb_detail(session, dashi, {})
    assert info is not None, "大师 第四季应匹配到 Maestro in Blue"
    assert info["id"] == "194764", f"串到中国剧了：{info['id']}"
    assert info["title"] == "大师 第四季"
    assert info["genreTitle"] == "剧情,爱情,犯罪"

    # 8) 手动纠正：大师 第四季（豆瓣 38197255）在 TMDB_OVERRIDES 里，
    #    直接按 TMDB ID 209504 取详情，不走标题搜索（TMDB 中文名叫
    #    “蓝色音乐节”，标题完全对不上，搜不到）。
    dashi_override = {"id": "38197255", "title": "大师 第四季",
                      "pubdate": ["2026-12-18(希腊)"],
                      "genres": ["剧情", "爱情", "犯罪"], "year": "2026"}
    maestro_detail = {"id": 209504, "name": "蓝色音乐节", "original_name": "Maestro",
                      "overview": "希腊剧", "vote_average": 6.6,
                      "first_air_date": "2022-10-13",
                      "poster_path": "/maestro.jpg", "backdrop_path": "/maestro_bg.jpg",
                      "genres": [{"id": 18, "name": "Drama"},
                                 {"id": 10749, "name": "Romance"},
                                 {"id": 80, "name": "Crime"}],
                      "origin_country": ["GR"], "vote_count": 45,
                      "status": "Returning Series"}
    session = _FakeSession([("/tv/209504", maestro_detail)])
    info = await fetch_tmdb_detail(session, dashi_override, {})
    assert info is not None, "手动纠正应直接取到 Maestro in Blue"
    assert info["id"] == "209504"
    assert info["title"] == "大师 第四季"
    assert info["genreTitle"] == "剧情,爱情,犯罪"
    assert info["posterPath"] == "/maestro.jpg"
    print("fetch_tmdb_detail mock OK")


def test_drop_reason():
    """清洗规则：去重、国产动画想看 <50、国产能高季数 + 低想看。"""
    def info(tmdb_id, genre, title=""):
        return {"id": tmdb_id, "genreTitle": genre, "title": title}
    def raw(title, wish, region="中国大陆"):
        pub = [f"2026-12-18({region})"] if region else ["2026-12-18"]
        d = {"title": title, "pubdate": pub}
        if wish is not None:
            d["wish_count"] = wish
        return d

    seen = set()
    # 去重：同一 TMDB ID 第二次出现要丢掉（用想看高的雪中悍刀行，避免被想看规则先丢）
    assert drop_reason(info("297921", "动画,动作冒险"), raw("雪中悍刀行", 2891), seen) is None
    seen.add("297921")
    assert drop_reason(info("297921", "动画,动作冒险"), raw("雪中悍刀行", 2891), seen) is not None
    # 国产动画想看 <50 丢掉（聚宝仙盆两条都因想看低被丢，去重还没轮到它）
    assert drop_reason(info("336708", "动画"), raw("谁让这个文盲修仙的 第八季", 5), set()) is not None
    assert drop_reason(info("335837", "动画"), raw("烛九阴 第十一季", 2), set()) is not None
    assert drop_reason(info("122612", "动画,剧情,动作冒险,科幻奇幻"), raw("万界独尊 第八季", 43), set()) is not None
    # 国产动画想看 >=50 保留
    assert drop_reason(info("297921", "动画,动作冒险"), raw("雪中悍刀行", 2891), set()) is None
    assert drop_reason(info("230246", "动画"), raw("第一序列 第二季", 1544), set()) is None
    # 国产高季数（>=10 季）+ 想看 <200 丢掉（持械入宋想看 92，逃不过季数规则）
    assert drop_reason(info("336651", "动画,动作冒险,剧情"), raw("持械入宋：第十二季", 92), set()) is not None
    assert drop_reason(info("999999", ""), raw("魏家逆子成首辅第十二季：文正篇", 4), set()) is not None
    # 非国产的低想看不丢（大师 第四季是希腊剧，想看 10 也要留）
    assert drop_reason(info("209504", "剧情,犯罪"), raw("大师 第四季", 10, "希腊"), set()) is None
    # 国产非动画的低想看不丢（恋战是剧情片，想看 9 也要留）
    assert drop_reason(info("888888", "剧情"), raw("恋战", 9), set()) is None
    # 国产动画但季数低、想看高也不丢；没有 wish_count 按 0 算
    assert drop_reason(info("777777", "动画"), raw("某新番 第二季", 300), set()) is None
    assert drop_reason(info("666666", "动画"), raw("某新番", None), set()) is not None
    print("drop_reason OK")


def test_match_cases():
    import asyncio
    asyncio.run(_run_match_cases())


if __name__ == "__main__":
    test_parse_pubdate()
    test_parse_region()
    test_title_match()
    test_country_ok()
    test_parse_first_air_date()
    test_platform_from_vendors()
    test_upcoming_window()
    test_chinese_numeral_to_int()
    test_extract_season()
    test_decisive_genre_ok()
    test_genre_overlap()
    test_search_queries()
    test_year_diff()
    test_drop_reason()
    test_match_cases()
    print("全部通过")
