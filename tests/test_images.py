"""发图：send_image 工具按直链或关键词准备图片，generate_image 画图改图，正文定稿后跟着发出；下载时防内网、防假图。"""

import base64
import json

import httpx
import openai
import pytest
from fakes import HIST, FakeMsg, chunk_text, chunk_tool, run, stream_of, use_model

from tgrok import captions, chat, config, tools, viewer, web
from tgrok.db import db
from tgrok.llm import RoundResult
from tgrok.tools import generate_image

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _two_rounds(*calls, tool="send_image"):
    rounds = []

    async def create(history, has_tools):
        rounds.append(list(history))
        if len(rounds) == 1:
            return stream_of([chunk_tool(i, tool, args) for i, args in enumerate(calls)])
        return stream_of([chunk_text("这就是长城")])

    use_model(create)
    return rounds


def test_image_by_url_is_sent_after_the_reply(monkeypatch):
    async def fetch(url):
        return PNG, "image/png"

    monkeypatch.setattr(web, "fetch_image", fetch)
    rounds = _two_rounds({"url": "https://example.com/wall.png", "caption": "八达岭"})
    msg = FakeMsg()
    ids, answer = run(chat.stream_reply(msg, HIST))
    assert msg.sent[0].text == "这就是长城" and msg.media == [("photo", PNG, "八达岭")]
    assert "图片已准备好" in rounds[1][-1]["content"]
    assert answer.startswith("这就是长城") and "发了 1 张图：#901 八达岭" in answer  # 追问时模型知道发过图、能按编号取


def test_image_by_query_picks_the_first_candidate_gemini_approves(monkeypatch):
    config.GEMINI_MEDIA_MODEL = "gemini-x"
    jpg = b"\xff\xd8\xff" + b"\x00" * 32

    async def search(query, n=8):
        return ["https://a.com/1.png", "https://b.com/2.jpg"]

    async def fetch(url):
        return (PNG, "image/png") if "1.png" in url else (jpg, "image/jpeg")

    async def check(data, mime, question):
        assert "长城" in question
        return data != PNG  # 第一张被判为不对题，第二张对题

    monkeypatch.setattr(web, "search_images", search)
    monkeypatch.setattr(web, "fetch_image", fetch)
    monkeypatch.setattr(viewer, "check", check)
    _two_rounds({"query": "长城"})
    msg = FakeMsg()
    run(chat.stream_reply(msg, HIST))
    assert msg.media == [("photo", jpg, None)]


def test_unverified_candidates_are_not_sent(monkeypatch):
    # 线上把光头强当成「司凤图」发了出去：没确认对题的候选以前会被当兜底发出
    config.GEMINI_MEDIA_MODEL = "gemini-x"

    async def search(query, n=8):
        return ["https://a.com/1.png", "https://b.com/2.png"]

    async def fetch(url):
        return PNG, "image/png"

    async def unsure(data, mime, question):
        return None  # 回答看不懂（超时、出错同理）

    monkeypatch.setattr(web, "search_images", search)
    monkeypatch.setattr(web, "fetch_image", fetch)
    monkeypatch.setattr(viewer, "check", unsure)
    rounds = _two_rounds({"query": "司凤版封面"})
    msg = FakeMsg()
    run(chat.stream_reply(msg, HIST))
    assert msg.media == [] and "没找到" in rounds[1][-1]["content"]


def test_searched_images_are_checked_by_the_caption_model_when_there_is_one(monkeypatch):
    # 线上：Gemini 渠道没了，核对全部失败，搜图连续两周一张都发不出去，而快读模型一直是好的
    config.GEMINI_MEDIA_MODEL = "gemini-x"
    jpg = b"\xff\xd8\xff" + b"\x00" * 32
    asked = []

    class Vision:
        model = "cheap-vision"

        async def run_round(self, history, tools_, on_text):
            text, image = history[0]["content"]
            asked.append(text["text"])
            return RoundResult(content="是。" if image["image_url"]["url"].startswith("data:image/jpeg") else "否")

    async def search(query, n=8):
        return ["https://a.com/1.png", "https://b.com/2.jpg"]

    async def fetch(url):
        return (PNG, "image/png") if "1.png" in url else (jpg, "image/jpeg")

    monkeypatch.setattr(captions, "_adapter", Vision())
    monkeypatch.setattr(web, "search_images", search)
    monkeypatch.setattr(web, "fetch_image", fetch)
    _two_rounds({"query": "长城"})
    msg = FakeMsg()
    run(chat.stream_reply(msg, HIST))
    assert msg.media == [("photo", jpg, None)] and "长城" in asked[0]


def test_photo_message_ids_are_returned_so_replies_to_the_photo_keep_context(monkeypatch):
    async def fetch(url):
        return PNG, "image/png"

    monkeypatch.setattr(web, "fetch_image", fetch)
    _two_rounds({"url": "https://example.com/wall.png"})
    msg = FakeMsg()
    ids, _ = run(chat.stream_reply(msg, HIST))
    assert ids == [msg.sent[0].message_id, 901]  # 正文那条和图片那条都记进对话历史


def test_fake_image_and_nothing_found_are_reported_to_the_model(monkeypatch):
    async def html_as_image(url):
        return b"<html>hotlink denied</html>", "image/jpeg"

    async def no_results(query, n=8):
        return []

    monkeypatch.setattr(web, "fetch_image", html_as_image)
    monkeypatch.setattr(web, "search_images", no_results)
    send = tools.REGISTRY["send_image"]

    async def scenario():
        from tgrok.tools.send_image import outbox
        outbox.set([])
        return (await send.run({"url": "https://a.com/x.jpg"}, None), await send.run({"query": "长城"}, None),
                await send.run({}, None))

    fake, missing, empty = run(scenario())
    assert not fake.ok and "不是图片" in fake.content
    assert not missing.ok and "没找到" in missing.content
    assert not empty.ok
    assert not run(send.run({"url": "https://a.com/x.jpg"}, None)).ok  # 不在回复里：发不了


def _image_api(monkeypatch, *responses):
    """假的图片接口，走真的 OpenAI SDK；依次返回 responses（最后一个重复用），返回收到的请求。"""
    config.IMAGE_GEN_MODEL = "gpt-image-2"
    seen = []

    async def handler(request):
        await request.aread()
        seen.append(request)
        return responses[min(len(seen), len(responses)) - 1]

    monkeypatch.setattr(generate_image, "_client", lambda ep: openai.AsyncOpenAI(
        base_url="https://img.example/v1", api_key="k", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))))
    return seen


def _drawn():
    return httpx.Response(200, json={"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode()}]})


def test_generated_image_is_sent_and_can_be_edited_by_its_number(monkeypatch):
    seen = _image_api(monkeypatch, _drawn())
    _two_rounds({"prompt": "黄色大耳朵鸟", "shape": "landscape"}, tool="generate_image")
    msg = FakeMsg()
    ids, answer = run(chat.stream_reply(msg, HIST))
    assert msg.media == [("photo", PNG, None)] and ids[-1] == 901 and "#901 黄色大耳朵鸟" in answer
    assert seen[0].url.path == "/v1/images/generations"
    assert json.loads(seen[0].content) == {"model": "gpt-image-2", "prompt": "黄色大耳朵鸟", "size": "1536x1024"}

    async def sent_photo(ref):
        assert ref["file_id"] == "sent901"
        return "data:image/png;base64," + base64.b64encode(PNG + b"first").decode()

    monkeypatch.setattr(captions, "data_url", sent_photo)
    _two_rounds({"prompt": "改成蓝色", "image_ids": [901]}, tool="generate_image")
    run(chat.stream_reply(FakeMsg(), HIST + [{"role": "assistant", "content": answer}, {"role": "user", "content": "改"}]))
    assert seen[1].url.path == "/v1/images/edits" and PNG + b"first" in seen[1].content


def test_attached_image_is_edited_and_a_missing_one_is_not_drawn_from_scratch(monkeypatch):
    seen = _image_api(monkeypatch, _drawn())
    photo = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG + b"mine").decode()}}
    _two_rounds({"prompt": "加顶帽子", "use_attached": True}, tool="generate_image")
    run(chat.stream_reply(FakeMsg(), [HIST[0], {"role": "user", "content": [{"type": "text", "text": "加帽子"}, photo]}]))
    assert seen[0].url.path == "/v1/images/edits" and PNG + b"mine" in seen[0].content

    for args in ({"prompt": "加顶帽子", "use_attached": True}, {"prompt": "加顶帽子", "image_ids": [12345]}):
        rounds = _two_rounds(args, tool="generate_image")
        msg = FakeMsg()
        run(chat.stream_reply(msg, HIST))
        assert msg.media == [] and "没有" in rounds[1][-1]["content"]
    assert len(seen) == 1


def test_image_api_failures_reach_the_model_without_leaking_the_key(monkeypatch):
    refused = httpx.Response(400, json={"error": {"message": "blocked by moderation", "code": "moderation_blocked"}})
    denied = httpx.Response(401, json={"error": {"message": "Incorrect API key provided: sk-secret"}})
    empty = httpx.Response(200, json={"created": 1, "data": []})
    _image_api(monkeypatch, refused, denied, empty)
    for expected in ("blocked by moderation", "HTTP 401", "没有返回图片"):
        rounds = _two_rounds({"prompt": "x"}, tool="generate_image")
        msg = FakeMsg()
        ids, _ = run(chat.stream_reply(msg, HIST))
        told = rounds[1][-1]["content"]
        assert expected in told and "sk-secret" not in told
        assert ids and msg.media == []  # 文字回复照常发


def test_no_more_images_are_drawn_than_one_reply_can_carry(monkeypatch):
    seen = _image_api(monkeypatch, _drawn())
    _two_rounds(*[{"prompt": f"图{i}"} for i in range(6)], tool="generate_image")
    msg = FakeMsg()
    run(chat.stream_reply(msg, HIST))
    assert len(seen) == 4 and len(msg.media[0][1]) == 4


def _draw(uid, *prompts):
    rounds = _two_rounds(*[{"prompt": p} for p in prompts], tool="generate_image")
    msg = FakeMsg(uid)
    run(chat.stream_reply(msg, HIST))
    sent = sum(len(m[1]) if m[0] == "group" else 1 for m in msg.media)
    return sent, [m["content"] for m in rounds[1] if m["role"] == "tool"]


def test_daily_picture_limit_counts_per_person_and_resets_at_midnight(monkeypatch):
    seen = _image_api(monkeypatch, _drawn())
    config.IMAGE_GEN_DAILY = 2
    sent, told = _draw(7, "一", "二", "三")  # 同一轮并发也不会超
    assert sent == 2 and "今天的 2 张" in told[2]
    assert _draw(7, "再来")[0] == 0 and len(seen) == 2  # 超了就不请求接口
    assert _draw(8, "别人")[0] == 1
    assert _draw(999, "管", "理", "员")[0] == 3
    db().execute("UPDATE image_quota SET ts = ts - 86400")
    assert _draw(7, "第二天")[0] == 1


def test_failed_pictures_do_not_use_up_the_daily_limit(monkeypatch):
    _image_api(monkeypatch, httpx.Response(500, json={}), httpx.Response(200, json={"created": 1, "data": []}), _drawn())
    config.IMAGE_GEN_DAILY = 1
    assert [_draw(7, "x")[0] for _ in range(4)] == [0, 0, 1, 0]


def test_image_model_link_is_downloaded_through_the_checked_path(monkeypatch):
    _image_api(monkeypatch, httpx.Response(200, json={"created": 1, "data": [{"url": "http://127.0.0.1/a.png"}]}))
    rounds = _two_rounds({"prompt": "x"}, tool="generate_image")
    msg = FakeMsg()
    run(chat.stream_reply(msg, HIST))
    assert msg.media == [] and "没画出来" in rounds[1][-1]["content"]  # 内网地址不下载


def test_fetch_image_refuses_redirects_into_the_private_network(monkeypatch):
    def handler(request):
        if request.url.host == "evil.com":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/admin.png"})
        if request.url.path == "/page":
            return httpx.Response(200, headers={"content-type": "text/html"}, text="<html>")
        if request.url.path == "/big.png":
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"x" * (web.IMAGE_MAX_BYTES + 1))
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    monkeypatch.setattr(web, "_http", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert run(web.fetch_image("https://ok.com/a.png")) == (PNG, "image/png")
    for url in ("https://evil.com/a.png", "http://10.0.0.1/a.png", "https://ok.com/page", "https://ok.com/big.png"):
        with pytest.raises(web.WebError):
            run(web.fetch_image(url))


def test_page_images_lists_the_main_image_and_skips_icons():
    page = ('<meta property="og:image" content="/cover.jpg">'
            '<img src="https://cdn.x.com/logo.png"><img data-src="//cdn.x.com/photo.webp" src="data:,">'
            '<img src="/static/icon-32.png"><img src="http://192.168.1.2/a.jpg">')
    assert web._page_images(page, "https://news.x.com/a/1") == [
        "https://news.x.com/cover.jpg", "https://cdn.x.com/photo.webp"]
