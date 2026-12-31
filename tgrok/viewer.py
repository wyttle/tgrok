"""看/听媒体，转述成文字：watch_media 工具、后台预读和 X 视频共用。按顺序用配了的第一种：

- GEMINI_MEDIA_MODEL：整段交给 Gemini。
- AUDIO_MODEL：抽出声音、截几帧画面，一起交给能听声音的模型（如 gpt-6.3-astra）。
- WHISPER_MODEL：说话在本机转写，画面截几帧交给快读模型（IMAGE_CAPTION_MODEL）看。也是 AUDIO_MODEL 失败时的后备。

后台预读：群里一出现视频、语音等就先完整转述一遍，按 Telegram 的 file_unique_id 缓存。
有人问到时转述多半已经好了，直接放进提问里，主模型不用再调工具、多等一轮；还没好时工具接着等这一份，
不重新下载、不重复请求。
"""

import asyncio
import json
import logging
import os
import sys
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable

from . import config, usage
from .i18n import t

logger = logging.getLogger(__name__)

TIMEOUT = 120  # 下载、处理各自的时长上限（秒）；本机转写排队的时间不算
HEAR_SECONDS = 90  # AUDIO_MODEL 的时长上限，超过就换本机转写
NO_AUDIO = "NO_AUDIO"  # 声音没送到时模型的回答：有的网关不报错，悄悄把音频丢掉
LISTEN_SECONDS = 75  # 本机转写最多花多久，没听完的部分注明
RESULT_CHARS = 6000  # 一份转述的长度上限
MAX_OUTPUT_TOKENS = 8192  # 思考型 Gemini 的思考也算在里面，给少了正文会被截断
JOBS_KEEP = 500  # 缓存的转述份数
CONCURRENCY = 4  # 同时进行的预读数，免得一群人连发视频时把请求一下子全打出去

Fetch = Callable[[], Awaitable[tuple[bytes, str]]]

_jobs: "OrderedDict[str, asyncio.Task]" = OrderedDict()
_used: set[str] = set()  # 转述已经交给过主模型的媒体：之后的 watch_media 按具体问题重新看
_slots: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
_listening: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
_adapter = None  # AUDIO_MODEL 的适配器


def enabled() -> bool:
    return bool(config.GEMINI_MEDIA_MODEL or config.AUDIO_MODEL or config.WHISPER_MODEL)


def model_name() -> str:
    return config.GEMINI_MEDIA_MODEL or config.AUDIO_MODEL or f"whisper-{config.WHISPER_MODEL}"


def _listen_lock() -> asyncio.Lock:
    """本机转写一次只跑一个：每个要占几百 MB 内存和大半 CPU。"""
    global _listening
    loop = asyncio.get_running_loop()
    if _listening is None or _listening[0] is not loop:
        _listening = (loop, asyncio.Lock())
    return _listening[1]


def _semaphore() -> asyncio.Semaphore:
    """每个事件循环一个（测试里每个用例一个循环）。"""
    global _slots
    loop = asyncio.get_running_loop()
    if _slots is None or _slots[0] is not loop:
        _slots = (loop, asyncio.Semaphore(CONCURRENCY))
    return _slots[1]


async def _generate(**kwargs):
    """一次 Gemini 媒体模型调用，成败和 token 都记进用量。"""
    from .llm import gemini as llm_gemini

    t0 = time.monotonic()
    try:
        resp = await llm_gemini.gemini_client.aio.models.generate_content(model=config.GEMINI_MEDIA_MODEL, **kwargs)
    except BaseException:
        usage.record("media", config.GEMINI_MEDIA_MODEL, 0, 0, time.monotonic() - t0, ok=False)
        raise
    spent = llm_gemini.usage_of(resp)
    usage.record("media", config.GEMINI_MEDIA_MODEL, spent.input, spent.output, time.monotonic() - t0)
    return resp


async def _listen(data: bytes, whisper: str = "") -> dict:
    """在子进程里截取画面，并抽出声音或（给了 whisper 模型时）转写说话，见 listen；被取消或超时时杀掉它。"""
    env = {**os.environ, "HF_HOME": os.environ.get("HF_HOME") or str(config.WHISPER_DIR)}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "tgrok.listen", whisper, str(LISTEN_SECONDS), env=env,
        cwd=config.ROOT, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await proc.communicate(data)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError("listen: " + " ".join(err.decode("utf-8", "replace").split())[-300:])
    return json.loads(out)


async def _hear(data: bytes, what: str, question: str) -> str:
    """把声音和截图一起交给 AUDIO_MODEL；没有声音时只看画面。声音没送到就抛错。"""
    global _adapter
    from . import llm

    heard = await _listen(data)
    if not heard["sound"]:
        return await _account(heard, what, question)
    if _adapter is None:
        _adapter = llm.make_adapter(config.audio_endpoint())
    ask = [t("watch_question", question=question), t("hear_sound", none=NO_AUDIO)]
    if heard["frames"]:
        ask.append(t("hear_frames", when=", ".join(f"{at}s" for at, _ in heard["frames"])))
    content = [{"type": "text", "text": "\n".join(ask)},
               {"type": "input_audio", "input_audio": {"data": heard["sound"], "format": "ogg"}}]
    content += [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{jpeg}"}}
                for _, jpeg in heard["frames"]]

    async def ignore(_):
        pass

    t0 = time.monotonic()
    try:
        result = await _adapter.run_round([{"role": "system", "content": t("watch_viewer_prompt", what=what)},
                                           {"role": "user", "content": content}], None, ignore)
    except BaseException:
        usage.record("media", _adapter.model, 0, 0, time.monotonic() - t0, ok=False)
        raise
    text = result.content.strip()
    ok = bool(text) and NO_AUDIO not in text[:40]
    usage.record("media", _adapter.model, result.usage.input, result.usage.output, time.monotonic() - t0, ok=ok)
    if not ok:
        raise RuntimeError("audio did not reach the model" if text else "empty reply")
    return text[:RESULT_CHARS] + ("\n" + t("watch_speech_cut") if heard["cut"] else "")


async def _transcribe(data: bytes, what: str, question: str) -> str:
    async with _listen_lock(), asyncio.timeout(TIMEOUT):
        t0 = time.monotonic()
        heard = await _listen(data, config.WHISPER_MODEL)
        usage.record("media", f"whisper-{config.WHISPER_MODEL}", 0, 0, time.monotonic() - t0)
        return await _account(heard, what, question)


async def _account(heard: dict, what: str, question: str) -> str:
    """本机转写的说话加上快读模型看到的画面，写成一份转述。"""
    from . import captions

    speech = "\n".join(f"[{at}s] {text}" for at, text in heard["speech"])
    parts = []
    if speech:
        parts.append(t("watch_speech") + "\n" + speech + ("\n" + t("watch_speech_cut") if heard["cut"] else ""))
    elif heard["audio"]:
        parts.append(t("watch_no_speech"))
    if heard["frames"]:
        seen = ""
        if captions.available():
            when = ", ".join(f"{at}s" for at, _ in heard["frames"])
            seen = await captions.look([f"data:image/jpeg;base64,{jpeg}" for _, jpeg in heard["frames"]],
                                       t("watch_frames_prompt", what=what, when=when, question=question,
                                         speech=speech[:RESULT_CHARS // 2] or t("watch_no_speech")))
        parts.append(t("watch_frames", n=len(heard["frames"])) + "\n" + seen if seen else t("watch_no_frames"))
    return "\n\n".join(parts)[:RESULT_CHARS]


async def look(data: bytes, mime: str, what: str, question: str) -> str:
    """看/听这段媒体，按问题转述；空回复返回空串。"""
    if config.GEMINI_MEDIA_MODEL:
        from .llm import gemini as llm_gemini

        g = llm_gemini.gtypes
        async with asyncio.timeout(TIMEOUT):
            resp = await _generate(
                contents=[g.Part.from_bytes(data=data, mime_type=mime), t("watch_question", question=question)],
                config=g.GenerateContentConfig(system_instruction=t("watch_viewer_prompt", what=what),
                                               max_output_tokens=MAX_OUTPUT_TOKENS),
            )
        return (getattr(resp, "text", None) or "").strip()[:RESULT_CHARS]
    if mime.startswith("image/"):
        from . import captions, media

        if not captions.available():
            return ""
        async with asyncio.timeout(TIMEOUT):
            return await captions.look([media.to_data_url(data, mime)], question)
    if config.AUDIO_MODEL:
        try:
            async with asyncio.timeout(HEAR_SECONDS):
                return await _hear(data, what, question)
        except Exception as e:
            if not config.WHISPER_MODEL:
                raise
            logger.warning("%s 没听成（%s），改用本机转写：%s: %.200s", config.AUDIO_MODEL, what, type(e).__name__, e)
    return await _transcribe(data, what, question)


async def look_at(fetch: Fetch, what: str, question: str) -> str:
    async with asyncio.timeout(TIMEOUT):
        data, mime = await fetch()
    return await look(data, mime, what, question)


async def check(data: bytes, mime: str, question: str) -> bool | None:
    """快速判断题：图里是不是某样东西。只要一个「是/否」，思考压到最低、输出很短（完整转述要 20~30 秒，
    这个几秒）；模型不支持 thinking_level 时去掉再试。回答看不懂返回 None。"""
    from .llm import gemini as llm_gemini

    g = llm_gemini.gtypes
    contents = [g.Part.from_bytes(data=data, mime_type=mime), question]
    options = dict(system_instruction=t("image_check_system"), max_output_tokens=256)
    for thinking in (g.ThinkingConfig(thinking_level=g.ThinkingLevel.LOW), None):
        try:
            resp = await _generate(contents=contents, config=g.GenerateContentConfig(**options, thinking_config=thinking))
            break
        except Exception as e:
            if thinking is None or "thinking" not in str(e).lower():
                raise
    return verdict(getattr(resp, "text", None) or "")


def verdict(answer: str) -> bool | None:
    """「是/否」的回答 → True / False；看不懂返回 None。"""
    answer = answer.strip().lower()
    if answer.startswith(("是", "yes")):
        return True
    if answer.startswith(("否", "no", "不")):
        return False
    return None

async def _prefetch(fetch: Fetch, what: str) -> str:
    async with _semaphore():
        try:
            text = await look_at(fetch, what, t("watch_default"))
        except Exception as e:
            logger.warning("预读媒体失败（%s）：%s: %.200s", what, type(e).__name__, e)
            return ""
    logger.info("预读媒体完成（%s）：%d 字", what, len(text))
    return text


def start(uid: str, fetch: Fetch, what: str) -> asyncio.Task:
    """开始（或复用）一份后台转述；失败时结果是空串。"""
    job = _jobs.get(uid)
    if job is None:
        job = _jobs[uid] = asyncio.create_task(_prefetch(fetch, what))
        while len(_jobs) > JOBS_KEEP:
            _used.discard(_jobs.popitem(last=False)[0])
    _jobs.move_to_end(uid)
    return job


def job(uid: str) -> asyncio.Task | None:
    """这份媒体的后台转述任务；没预读过或被取消了（比如事件循环结束）返回 None。"""
    job = _jobs.get(uid)
    return None if job is None or job.cancelled() else job


def ready(uid: str) -> str | None:
    """已经完成的转述；还没好、失败了或没预读过返回 None。"""
    job = _jobs.get(uid)
    if job is None or not job.done() or job.cancelled():
        return None
    return job.result() or None


def mark_used(uid: str) -> None:
    _used.add(uid)


def used(uid: str) -> bool:
    return uid in _used


def clear() -> None:
    global _adapter
    _adapter = None
    for job in _jobs.values():
        job.cancel()
    _jobs.clear()
    _used.clear()
