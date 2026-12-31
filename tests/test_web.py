"""联网层：只读公网地址、HTML 正文提取、X 帖子。"""

import json

import httpx
import pytest
from fakes import run

from tgrok import config, tools, viewer, web, xposts

POST = {"text": "这届年轻人", "author": {"name": "小王", "screen_name": "wang"}, "created_timestamp": 1798422904,
        "likes": 5, "retweets": 2, "replies": 1, "views": 99, "replying_to": None, "community_note": {"text": "图是旧的"},
        "media": {"photos": [{"url": "https://pbs.twimg.com/a.jpg?name=orig"}],
                  "videos": [{"duration": 24.4, "thumbnail_url": "https://pbs.twimg.com/cover.jpg"}]},
        "article": {"title": "长文标题", "content": {"blocks": [{"text": "第一段"}, {"text": ""}, {"text": "第二段"}]}},
        "quote": {"text": "被引用的话", "author": {"name": "老李", "screen_name": "li"}, "media": None}}


def _x_api(monkeypatch, response):
    asked = []

    async def get(url, **kw):
        asked.append(url)
        return response

    async def fetch(url):
        if "cover" in url:
            raise web.WebError("下载失败")
        return b"\xff\xd8\xff" + url.encode(), "image/jpeg"

    monkeypatch.setattr(web._http, "get", get)
    monkeypatch.setattr(web, "fetch_image", fetch)
    return asked


def _open(url):
    call = {"id": "1", "function": {"name": "open_url", "arguments": json.dumps({"url": url})}}
    return run(tools.plan_round([call], None).execute())


def test_x_post_is_read_with_quote_article_and_pictures(monkeypatch):
    # 线上：直接打开 x.com 只拿到三百多字的空壳，还当成读取成功
    config.ENABLE_VISION = True
    asked = _x_api(monkeypatch, httpx.Response(200, json={"code": 200, "tweet": POST}))
    result, pictures = _open("https://x.com/wang/status/2137366691889987602?s=46")
    assert asked == ["https://api.fxtwitter.com/status/2137366691889987602"]
    for part in ("小王（@wang）", "这届年轻人", "图是旧的", "24 秒", "《长文标题》\n第一段\n第二段", "老李（@li）", "被引用的话"):
        assert part in result["content"]
    urls = [p["image_url"]["url"] for p in pictures["content"] if p["type"] == "image_url"]
    assert len(urls) == 1 and urls[0].startswith("data:image/jpeg;base64,")  # 封面没下载到，不影响别的

    config.ENABLE_VISION = False
    assert len(_open("https://twitter.com/wang/status/1")) == 1


def test_x_video_is_watched_and_said_so_when_it_is_not(monkeypatch):
    clip = {"id": "v1", "duration": 24, "thumbnail_url": None, "formats": [
        {"container": "m3u8", "url": "https://v/list"}, {"container": "mp4", "bitrate": 600_000, "url": "https://v/low.mp4"},
        {"container": "mp4", "bitrate": 2_000_000, "url": "https://v/mid.mp4"},
        {"container": "mp4", "bitrate": 25_000_000, "url": "https://v/huge.mp4"}]}
    _x_api(monkeypatch, httpx.Response(200, json={"tweet": {**POST, "quote": None, "media": {"videos": [clip]}}}))
    fetched = []

    async def fetch_video(url):
        fetched.append(url)
        return b"mp4", "video/mp4"

    async def look(data, mime, what, question):
        return "他说别用记事本写代码"

    monkeypatch.setattr(web, "fetch_video", fetch_video)
    monkeypatch.setattr(viewer, "look", look)
    assert "没看成" in _open("https://x.com/a/status/1")[0]["content"] and not fetched  # 没有能看视频的模型
    config.WHISPER_MODEL = "small"
    result = _open("https://x.com/a/status/1")[0]["content"]
    assert "他说别用记事本写代码" in result and "没看成" not in result
    assert fetched == ["https://v/mid.mp4"]  # 不超过大小上限的里面最清楚的
    clip["duration"] = 3600
    _x_api(monkeypatch, httpx.Response(200, json={"tweet": {**POST, "quote": None, "media": {"videos": [clip]}}}))
    assert "没看成" in _open("https://x.com/a/status/1")[0]["content"] and len(fetched) == 1


@pytest.mark.parametrize("response, reason", [
    (httpx.Response(404, json={"code": 404, "tweet": None}), "已删除"),
    (httpx.Response(200, text="<html></html>"), "失败"),
])
def test_unreadable_x_posts_say_why(monkeypatch, response, reason):
    _x_api(monkeypatch, response)
    assert reason in _open("https://x.com/a/status/1")[0]["content"]


def test_only_x_post_links_go_to_the_x_reader(monkeypatch):
    asked = _x_api(monkeypatch, None)
    assert "/status/" in _open("https://x.com/i/article/2135629148018429952")[0]["content"] and not asked
    assert xposts.post_id("https://mobile.twitter.com/a/statuses/12/photo/1") == "12"
    assert xposts.post_id("https://notx.com/a/status/12") is None and not xposts.is_x("https://netflix.com/x.com")


def test_only_public_http_urls_are_fetched():
    assert web._is_public_http_url("https://a.com/x")
    assert not web._is_public_http_url("http://127.0.0.1/x")
    assert not web._is_public_http_url("http://localhost/x")
    assert not web._is_public_http_url("file:///etc/passwd")


def test_html_text_extraction_prefers_main_content():
    title, text = web._html_to_text("<html><head><title>T</title></head><body><main><p>Hi</p></main></body></html>")
    assert title == "T" and "Hi" in text
