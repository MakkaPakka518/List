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
    parse_first_air_date,
    parse_pubdate,
    platform_from_vendors,
)


def test_parse_pubdate():
    assert parse_pubdate(["2026-12-16(中国大陆)"]) == datetime.date(2026, 12, 16)
    assert parse_pubdate(["2027(未定)"]) is None
    assert parse_pubdate([]) is None
    assert parse_pubdate(None) is None
    assert parse_pubdate("2026-02-30(中国大陆)") is None  # 非法日期
    print("parse_pubdate OK")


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


if __name__ == "__main__":
    test_parse_pubdate()
    test_parse_first_air_date()
    test_platform_from_vendors()
    test_upcoming_window()
    print("全部通过")
