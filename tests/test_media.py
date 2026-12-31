"""视频、语音等交给 Gemini 看/听：消息里的说明、watch_media 工具、看不了时的降级、旁听记录。"""

import asyncio
import base64
import io
import sys

import av
import numpy as np
import pytest
from PIL import Image
from fakes import BOT_USER, CTX, NOW, FakeMsg, capture_replies, chunk_text, chunk_tool, group, ns, run, stream_of, \
    update_of, use_model, user
from telegram import Message, MessageEntity, Update, Video, Voice

from tgrok import captions, chat, config, handlers, listen, media, tg_auth, tools, viewer
from tgrok.i18n import t
from tgrok.llm import RoundResult
from tgrok.llm import gemini as llm_gemini
from tgrok.llm import responses
from tgrok.memory import store

CHAT = -100  # 和 FakeMsg 的 chat_id 一致：工具按（聊天, media_id）取媒体


@pytest.fixture
def gemini(monkeypatch):
    """假的 Gemini 媒体模型：记下每次请求，按 replies 依次回答（异常就抛出）。"""
    calls, replies = [], []

    async def generate_content(model, contents, config):
        calls.append({"model": model, "contents": contents, "config": config})
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return ns(text=reply)

    monkeypatch.setattr(llm_gemini, "gemini_client", ns(aio=ns(models=ns(generate_content=generate_content))))
    monkeypatch.setattr(llm_gemini, "gtypes", ns(Part=ns(from_bytes=lambda data, mime_type: (data, mime_type)),
                                                 GenerateContentConfig=lambda **kw: kw))
    config.GEMINI_MEDIA_MODEL = "gemini-x"
    return calls, replies


def test_fresh_voice_is_prefetched_and_the_tool_reuses_it(monkeypatch, gemini):
    """语音一到就在后台转述；主模型调 watch_media 时等这一份，不重复请求；再问具体问题才另看一次。"""
    calls, replies = gemini
    replies.extend(["她说：明天八点集合。", "语气很急。"])
    captured = capture_replies(monkeypatch)
    chat_obj = group(CHAT)
    bot_msg = Message(10, NOW, chat_obj, from_user=BOT_USER, text="几点集合？")
    voice = Message(11, NOW, chat_obj, from_user=user(999, "Alice"), reply_to_message=bot_msg,
                    voice=Voice("vfid", "vuid", 8, mime_type="audio/ogg"))
    assert handlers.MESSAGE_FILTER.check_update(Update(1, message=voice))
    rounds = []

    async def create(working, has_tools):
        rounds.append(list(working))
        if len(rounds) == 1:
            return stream_of([chunk_tool(0, "watch_media", {"media_id": 11, "question": "说了啥"})])
        if len(rounds) == 2:
            return stream_of([chunk_tool(0, "watch_media", {"media_id": 11, "question": "语气怎样"})])
        return stream_of([chunk_text("明天八点，挺急的。")])

    async def scenario():
        await handlers.handle_message(update_of(voice), CTX)
        history = captured[-1]
        assert t("media_watchable", what="语音（8 秒）", id=11) in history[-1]["content"]  # 刚发来，转述还没好
        use_model(create)
        msg = FakeMsg()
        return msg, await chat.stream_reply(msg, history)

    msg, (_, answer) = run(scenario())
    assert answer == "明天八点，挺急的。"
    assert [c["contents"][1] for c in calls] == ["它想知道：完整描述这段内容。", "它想知道：语气怎样"]
    data, mime = calls[0]["contents"][0]
    assert calls[0]["model"] == "gemini-x" and mime == "audio/ogg" and data.startswith(b"RIFF")
    assert rounds[1][-1]["content"].startswith("她说：明天八点集合。")
    assert rounds[2][-1]["content"] == "语气很急。"
    assert any("查看媒体: 说了啥" in x for x in msg.log)


def test_quoting_an_already_heard_voice_puts_the_transcript_in_the_question(monkeypatch, gemini):
    """旁听时已经转述好的语音，被人引用提问时直接带上转述，主模型不用再调工具；话算在发语音的人头上。"""
    calls, replies = gemini
    replies.append("老王说：周五晚上八点开黑。")
    captured = capture_replies(monkeypatch)
    tg_auth.allowed_users.add(5)
    chat_obj = group(CHAT)
    voice = Message(50, NOW, chat_obj, from_user=user(7, "老王"), voice=Voice("v", "vu", 6))
    ask = Message(51, NOW, chat_obj, from_user=user(5, "阿强"), text="@bot 他说几点", reply_to_message=voice,
                  entities=[MessageEntity(MessageEntity.MENTION, 0, 4)])

    async def scenario():
        await handlers.handle_message(update_of(voice), CTX)  # 没叫 bot：只预读
        await viewer.job("vu")
        await handlers.handle_message(update_of(ask), CTX)

    run(scenario())
    content = captured[-1][-1]["content"]
    assert "发送者：老王（id 7）（不是提问者）" in content and "老王说：周五晚上八点开黑。" in content
    assert "最近的群聊" not in content  # 被引用的那条不在最近群聊里重复出现
    assert len(calls) == 1


def test_without_media_model_caption_is_kept_and_video_marked_unseen(monkeypatch):
    captured = capture_replies(monkeypatch)
    tg_auth.allowed_users.add(5)
    chat_obj = group(CHAT)
    video = Message(20, NOW, chat_obj, from_user=user(6, "小李"), caption="笑死", video=Video("vid", "vuid", 640, 360, 12))
    ask = Message(21, NOW, chat_obj, from_user=user(5, "阿强"), text="@bot 这是真的吗", reply_to_message=video,
                  entities=[MessageEntity(MessageEntity.MENTION, 0, 4)])
    run(handlers.handle_message(update_of(ask), CTX))
    content = captured[-1][-1]["content"]
    assert "笑死" in content and t("media_unseen", what="视频（12 秒）") in content and "这是真的吗" in content
    assert "watch_media" not in [s["function"]["name"] for s in tools.schemas()]
    assert not media.watch_cache


def test_oversized_unknown_or_failed_media_is_reported_as_not_viewed(gemini):
    calls, replies = gemini
    watch = tools.REGISTRY["watch_media"]
    big = Message(30, NOW, group(CHAT), from_user=user(6, "小李"),
                  video=Video("big", "bu", 640, 360, 300, file_size=30 * 1024 * 1024))
    assert media.media_note(big) == t("media_too_large", what="视频（300 秒）")
    media.offer_to_watch(CTX.bot, big)
    assert run(watch.run({"media_id": 30, "question": "拍的啥"}, CHAT)).content == t("watch_unknown")

    clip = Message(31, NOW, group(CHAT), from_user=user(6, "小李"), video=Video("v", "u", 640, 360, 5))
    media.offer_to_watch(CTX.bot, clip)
    assert run(watch.run({"media_id": 31, "question": "拍的啥"}, -999)).content == t("watch_unknown")  # 别的聊天拿不到
    replies.append(RuntimeError("503"))
    outcome = run(watch.run({"media_id": 31, "question": "拍的啥"}, CHAT))
    assert not outcome.ok and outcome.content == t("watch_failed", error="RuntimeError")


def _clip(seconds=4, sound=True):
    """红、蓝各半的小视频，可以带一段正弦音。"""
    out = io.BytesIO()
    with av.open(out, "w", format="mp4") as box:
        video = box.add_stream("mpeg4", rate=10)
        video.width, video.height, video.pix_fmt = 64, 48, "yuv420p"
        audio = box.add_stream("aac", rate=16000, layout="mono") if sound else None
        for i in range(seconds * 10):
            picture = np.zeros((48, 64, 3), np.uint8)
            picture[..., 0 if i < seconds * 5 else 2] = 255
            box.mux(video.encode(av.VideoFrame.from_ndarray(picture, format="rgb24")))
        box.mux(video.encode(None))
        if audio:
            wave = (np.sin(np.arange(seconds * 16000) * 0.1) * 9000).astype(np.int16)[None, :]
            frame = av.AudioFrame.from_ndarray(wave, format="s16", layout="mono")
            frame.sample_rate = 16000
            box.mux(audio.encode(frame))
            box.mux(audio.encode(None))
    return out.getvalue()


def test_listen_decodes_sound_and_frames_across_the_whole_clip():
    clip = _clip()
    assert abs(len(listen.pcm(clip)) / listen.SAMPLE_RATE - 4) < 0.3
    shots = listen.frames(clip)
    assert len(shots) == listen.FRAMES and shots[0][0] == 0 and shots[-1][0] == 3
    first, last = (Image.open(io.BytesIO(base64.b64decode(jpeg))).convert("RGB").getpixel((32, 24))
                   for _, jpeg in (shots[0], shots[-1]))
    assert first[0] > 150 > first[2] and last[2] > 150 > last[0]  # 前半红、后半蓝
    assert listen.pcm(_clip(sound=False)) is None
    sound, cut = listen.ogg(clip)
    assert abs(len(listen.pcm(sound)) / listen.SAMPLE_RATE - 4) < 0.3 and not cut
    assert listen.ogg(_clip(sound=False)) == (b"", False)


@pytest.fixture
def local(monkeypatch):
    """没有 Gemini，用本机转写：假的转写结果 heard 和快读模型。"""
    config.WHISPER_MODEL = "small"
    heard = {"speech": [[0, "周五晚上"], [3, "八点开黑"]], "cut": False, "audio": True, "frames": []}
    shown = []

    async def fake_listen(data, whisper=""):
        return {**heard, "sound": ""} if whisper else {**heard, "speech": [], "sound": "T2dn"}

    class Vision:
        model = "cheap-vision"

        async def run_round(self, history, tools_, on_text):
            shown.append(history[0]["content"])
            return RoundResult(content="两个人坐在电脑前")

    monkeypatch.setattr(viewer, "_listen", fake_listen)
    monkeypatch.setattr(captions, "_adapter", Vision())
    return heard, shown


def test_voice_and_video_are_understood_without_gemini(local):
    # 线上：Gemini 渠道没了以后，视频和语音近两个月一直看不了
    heard, shown = local
    voice = Message(60, NOW, group(CHAT), from_user=user(6, "小李"), voice=Voice("v", "u60", 8))

    async def scenario():
        await media.prefetch(CTX.bot, voice)
        return media.media_note(voice)

    note = run(scenario())
    assert "[0s] 周五晚上\n[3s] 八点开黑" in note and not shown  # 语音没有画面，不找看图模型

    heard["frames"] = [[1, "AAAA"], [5, "BBBB"]]
    text = run(viewer.look(b"x", "video/mp4", "视频（8 秒）", "他们在干嘛"))
    assert "八点开黑" in text and "两个人坐在电脑前" in text
    prompt, *images = shown[0]
    assert "他们在干嘛" in prompt["text"] and "1s, 5s" in prompt["text"] and "八点开黑" in prompt["text"]
    assert [i["image_url"]["url"][-4:] for i in images] == ["AAAA", "BBBB"]


def test_audio_model_listens_and_local_transcription_steps_in(local, monkeypatch):
    # 线上：网关号池里有的账号不报错、悄悄丢掉音频
    heard, shown = local
    heard["frames"] = [[1, "AAAA"], [5, "BBBB"]]
    config.AUDIO_MODEL = "ears"
    sent, replies = [], ["他说三瓶可乐，背景在放歌", "NO_AUDIO", RuntimeError("502")]

    class Ears:
        model = "ears"

        async def run_round(self, history, tools_, on_text):
            sent.append(history)
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return RoundResult(content=reply)

    monkeypatch.setattr(viewer, "_adapter", Ears())

    def look():
        return run(viewer.look(b"x", "video/mp4", "视频（8 秒）", "带几瓶"))

    text = look()
    assert "他说三瓶可乐，背景在放歌" in text and "两个人坐在电脑前" in text and "八点开黑" not in text
    assert "三瓶可乐" in shown[0][0]["text"] and len(shown[0]) == 3  # 看画面的模型知道听到了什么
    question, *rest = responses.to_responses_input(sent[0])[1][0]["content"]
    assert "带几瓶" in question["text"]
    # 只给声音：带上截图时，声音丢了它会照着字幕编
    assert rest == [{"type": "input_audio", "audio_url": "data:audio/ogg;base64,T2dn"}]
    for _ in range(2):  # 音频没送到、接口报错
        assert "八点开黑" in look()
    config.WHISPER_MODEL = ""
    replies.append("NO_AUDIO")
    with pytest.raises(RuntimeError):
        look()


def test_a_listener_that_never_finishes_is_killed(monkeypatch):
    config.WHISPER_MODEL = "small"
    started = []
    real = asyncio.create_subprocess_exec

    async def hang(*args, **kw):
        started.append(await real(sys.executable, "-c", "import time; time.sleep(60)", **kw))
        return started[0]

    async def fetch():
        return b"x", "audio/ogg"

    monkeypatch.setattr(asyncio, "create_subprocess_exec", hang)
    monkeypatch.setattr(viewer, "TIMEOUT", 0.5)
    with pytest.raises(TimeoutError):
        run(viewer.look_at(fetch, "语音", "?"))
    assert started[0].returncode is not None


def test_overheard_voice_is_logged_with_a_tag():
    config.MEMORY_OBSERVE_CHATS = {CHAT}
    voice = Message(40, NOW, group(CHAT), from_user=user(6, "小李"), voice=Voice("v", "u", 8))
    run(handlers.handle_message(update_of(voice), CTX))
    assert [m.text for m in store.search_messages(CHAT, "")] == ["[语音（8 秒）]"]
