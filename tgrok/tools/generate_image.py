"""generate_image：用 IMAGE_GEN_MODEL（如 gpt-image-2）画图，或者拿已有的图来改。

走 OpenAI 的图片接口：没有参考图用 /images/generations，有参考图用 /images/edits。参考图可以是这段对话里
附的图，也可以是带 #编号 的图（群友发的、bot 自己发过的）。画好的图放进 send_image 的 outbox，跟在回复后面发出。
"""

import base64
import logging
import time
from contextvars import ContextVar

import openai

from .. import captions, config, media, tg_auth, usage, web
from ..db import db, schema
from ..i18n import t
from . import Outcome, Tool, failed
from .send_image import CAPTION_CHARS, MAX_IMAGES, Image, outbox

logger = logging.getLogger(__name__)

TIMEOUT = 240  # 一张图最多等几秒
MAX_REFERENCES = 4
SOURCE_CHARS = 80  # 没写说明时，对话历史里用描述的开头指代这张图
SIZES = {"square": "1024x1024", "landscape": "1536x1024", "portrait": "1024x1536"}

# 这段对话里最近一次附的图（data URL），chat.stream_reply 设置
attached: ContextVar[list[str]] = ContextVar("attached_images", default=[])
# 这条回复的提问者，每日张数算在他头上；chat.stream_reply 设置
requester: ContextVar[int | None] = ContextVar("image_requester", default=None)

# 只留当天的，隔天自动删。/forgetme 不清：不然删一次记录就能重新画
schema("""
CREATE TABLE IF NOT EXISTS image_quota (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    ts REAL NOT NULL
);
""")


def _reserve() -> tuple[bool, int | None]:
    """开画前占掉提问者今天的一张，返回（还有没有名额, 登记的行号）；不限张数时行号为 None。
    先占再画，同一轮并发画几张也不会超。"""
    user_id = requester.get()
    if not config.IMAGE_GEN_DAILY or user_id is None or tg_auth.is_admin(user_id):
        return True, None
    now, conn = time.time(), db()
    conn.execute("DELETE FROM image_quota WHERE ts < ?", (usage.today_start(now),))
    used = conn.execute("SELECT COUNT(*) FROM image_quota WHERE user_id = ?", (user_id,)).fetchone()[0]
    if used >= config.IMAGE_GEN_DAILY:
        return False, None
    return True, conn.execute("INSERT INTO image_quota(user_id, ts) VALUES (?, ?)", (user_id, now)).lastrowid


def _refund(row: int | None) -> None:
    """没画出来就把名额还回去。画到一半被取消的不还：接口那边已经在画了。"""
    if row is not None:
        db().execute("DELETE FROM image_quota WHERE id = ?", (row,))


def attached_images(history: list[dict]) -> list[str]:
    """对话里最近一条带图的 user 消息上的图。"""
    for m in reversed(history):
        if m["role"] == "user" and isinstance(m.get("content"), list):
            urls = [p["image_url"]["url"] for p in m["content"] if p.get("type") == "image_url"]
            if urls:
                return urls
    return []


class _BadReference(Exception):
    """参考图取不到；文案直接交给模型。"""


def _client(endpoint: config.LLMEndpoint) -> openai.AsyncOpenAI:
    return openai.AsyncOpenAI(
        base_url=endpoint.base_url, api_key=endpoint.api_key, timeout=TIMEOUT, max_retries=0,
        default_headers={"User-Agent": config.LLM_USER_AGENT} if config.LLM_USER_AGENT else None)


def _upload(i: int, url: str) -> tuple[str, bytes, str]:
    """data URL → 上传用的（文件名, 内容, MIME）。"""
    head, _, body = url.partition(",")
    mime = head.removeprefix("data:").split(";")[0]
    return f"image{i}.{mime.split('/')[-1]}", base64.b64decode(body), mime


async def _references(args: dict, chat_id: int | None) -> list[str]:
    urls = []
    if args.get("use_attached"):
        urls += attached.get()
        if not urls:
            raise _BadReference(t("generate_no_attached"))
    for raw in args.get("image_ids") or []:
        try:
            ref = captions.viewable(chat_id, int(raw))
        except (TypeError, ValueError):
            ref = None
        if ref is None:
            raise _BadReference(t("view_image_unknown"))
        try:
            urls.append(await captions.data_url(ref))
        except Exception as e:
            logger.warning("下载参考图失败（消息 %s）：%s", raw, type(e).__name__)
            raise _BadReference(t("view_image_failed", error=type(e).__name__)) from e
    if len(urls) > MAX_REFERENCES:
        raise _BadReference(t("generate_too_many_references", n=MAX_REFERENCES))
    return urls


async def _draw(endpoint: config.LLMEndpoint, prompt: str, size: str | None, references: list[str]):
    """请求一张图，返回（图片内容, 接口报的用量）；接口没给图时内容为空。"""
    kwargs = {"model": endpoint.model, "prompt": prompt} | ({"size": size} if size else {})
    async with _client(endpoint) as client:
        if references:
            files = [_upload(i, url) for i, url in enumerate(references)]
            resp = await client.images.edit(image=files, **kwargs)
        else:
            resp = await client.images.generate(**kwargs)
    item = resp.data[0] if resp.data else None
    if item is not None and item.b64_json:
        data = base64.b64decode(item.b64_json)
    elif item is not None and item.url:  # 有的中转只给链接
        data, _ = await web.fetch_image(item.url)
    else:
        data = b""
    return data, resp.usage


def _reason(e: Exception) -> str:
    """交给模型的失败原因。只有 400（多半是内容审核或参数不对）带接口原话，别的错误原话可能带 key 或内部地址。"""
    if isinstance(e, openai.BadRequestError):
        body = e.body if isinstance(e.body, dict) else {}
        return str(body.get("message") or e.message)[:300]
    if isinstance(e, openai.APITimeoutError):
        return t("watch_timeout")
    if isinstance(e, openai.APIStatusError):
        return f"HTTP {e.status_code}"
    return str(e) if isinstance(e, web.WebError) else type(e).__name__


class GenerateImageTool(Tool):
    name = "generate_image"
    description = (
        "Create a new picture with an image model, or edit existing pictures. Use it when someone asks you to draw, "
        "design, or make an image, meme, sticker, logo, or poster, or to change a picture (restyle, add or remove "
        "something, combine several). For a real photo of something that exists, use send_image instead. To edit, "
        "set use_attached for the images attached in this conversation, or pass image_ids for images marked "
        "#<id> in the chat, including ones you sent. Takes up to a few minutes; the result is sent after your reply."
    )
    parameters = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": (
                "What to draw or what to change, complete and specific: subject, style, composition, and any text to "
                "appear in the image, quoted exactly. The image model can't see the chat, so describe in-jokes and "
                "characters by how they look. When editing, also say what must stay the same.")},
            "use_attached": {"type": "boolean", "description": (
                "Work from the images most recently attached to a question in this conversation.")},
            "image_ids": {"type": "array", "items": {"type": "integer"},
                          "description": "Numbers after # of the images to work from."},
            "shape": {"type": "string", "enum": list(SIZES), "description": "Omit to let the image model choose."},
            "caption": {"type": "string", "description": "Optional short caption shown under the image."},
        },
        "required": ["prompt"],
    }

    def enabled(self) -> bool:
        return bool(config.IMAGE_GEN_MODEL)

    def prompt_note(self) -> str:
        return t("generate_image_prompt")

    def label(self, args: dict) -> str:
        key = "tool_edit_image" if args.get("use_attached") or args.get("image_ids") else "tool_generate_image"
        return t(key, what=" ".join(str(args.get("caption") or args.get("prompt") or "").split())[:40])

    async def run_batch(self, args_list: list[dict], chat_id: int | None) -> list[Outcome]:
        # 每张都要花钱花时间：超出一条回复能发的张数就不去画
        pending = outbox.get()
        free = MAX_IMAGES - len(pending) if pending is not None else len(args_list)
        outcomes = await super().run_batch(args_list[:free], chat_id)
        return outcomes + [failed(t("image_limit", n=MAX_IMAGES))] * (len(args_list) - len(outcomes))

    async def run(self, args: dict, chat_id: int | None) -> Outcome:
        pending = outbox.get()
        if pending is None:
            return failed(t("image_no_reply"))
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return failed(t("generate_need_prompt"))
        try:
            references = await _references(args, chat_id)
        except _BadReference as e:
            return failed(str(e))
        allowed, quota = _reserve()
        if not allowed:
            return failed(t("generate_quota", n=config.IMAGE_GEN_DAILY))
        endpoint = config.image_gen_endpoint()
        t0 = time.monotonic()
        try:
            data, spent = await _draw(endpoint, prompt, SIZES.get(args.get("shape")), references)
        except (openai.OpenAIError, web.WebError, ValueError) as e:
            _refund(quota)
            usage.record("image", endpoint.model, 0, 0, time.monotonic() - t0, ok=False)
            logger.warning("生成图片失败（%.1fs，%s）：%.300s", time.monotonic() - t0, type(e).__name__, e)
            return failed(t("generate_failed", error=_reason(e)))
        secs = time.monotonic() - t0
        mime = media.sniff_mime(data, "")
        usage.record("image", endpoint.model, getattr(spent, "input_tokens", None) or 0,
                     getattr(spent, "output_tokens", None) or 0, secs, ok=bool(mime))
        if not mime:
            _refund(quota)
            return failed(t("generate_failed", error=t("generate_no_image")))
        caption = str(args.get("caption") or "").strip()[:CAPTION_CHARS]
        pending.append(Image(data, mime, caption, " ".join(prompt.split())[:SOURCE_CHARS]))
        logger.info("生成图片 %.1fs（参考图 %d 张，%d KB）：%.80s", secs, len(references), len(data) // 1024, prompt)
        return Outcome(t("image_queued", n=len(pending)), True, t("res_image"))
