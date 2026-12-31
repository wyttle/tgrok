"""读 X（推特）帖子：x.com 的网页没登录只有一个空壳，改从 fxtwitter 的公开接口取正文、引用、长文和配图。"""

import asyncio
import base64
import logging
import re
from datetime import datetime
from urllib.parse import urlparse

from . import config, media, web
from .i18n import t

logger = logging.getLogger(__name__)

API = "https://api.fxtwitter.com/status/"
_HOSTS = {"x.com", "twitter.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com", "fixvx.com"}
_STATUS_RE = re.compile(r"/status(?:es)?/(\d+)")


def is_x(url: str) -> bool:
    try:
        host = (urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host.removeprefix("www.").removeprefix("mobile.") in _HOSTS


def post_id(url: str) -> str | None:
    """帖子链接里的编号；不是 X 的帖子返回 None。"""
    m = _STATUS_RE.search(url) if is_x(url) else None
    return m.group(1) if m else None


def _describe(post: dict) -> str:
    """一条帖子的文字：谁、什么时候、说了什么、带了什么。"""
    author = post.get("author") or {}
    stamp = post.get("created_timestamp")
    when = datetime.fromtimestamp(stamp, config.BOT_TZ).strftime("%Y-%m-%d %H:%M") if stamp else "?"
    lines = [t("x_author", name=author.get("name") or "?", handle=author.get("screen_name") or "?", when=when)]
    if post.get("replying_to"):
        lines.append(t("x_replying", handle=post["replying_to"]))
    if post.get("text"):
        lines.append(post["text"])
    found = post.get("media") or {}
    if found.get("photos"):
        lines.append(t("x_photos", n=len(found["photos"])))
    for video in found.get("videos") or []:
        lines.append(t("x_video", n=round(video.get("duration") or 0)))
    community = post.get("community_note")
    if community:
        lines.append(t("x_note", text=community.get("text") if isinstance(community, dict) else community))
    article = post.get("article")
    if article:
        blocks = (article.get("content") or {}).get("blocks") or []
        body = "\n".join(b["text"] for b in blocks if b.get("text")) or article.get("preview_text") or ""
        lines.append(t("x_article", title=article.get("title") or "") + "\n" + body)
    return "\n".join(lines)


def _pictures(post: dict) -> list[str]:
    """帖子里能看的图：照片，以及视频的封面。"""
    found = post.get("media") or {}
    return ([p["url"].replace("name=orig", "name=large") for p in found.get("photos") or [] if p.get("url")]
            + [v["thumbnail_url"] for v in found.get("videos") or [] if v.get("thumbnail_url")])


async def _picture(url: str) -> str | None:
    try:
        data, _ = await web.fetch_image(url)
    except web.WebError:
        return None
    mime = media.sniff_mime(data, "")
    return f"data:{mime};base64," + base64.b64encode(data).decode() if mime else None


async def read(pid: str) -> tuple[str, list[str]]:
    """返回（给模型的文字, 配图的 data URL）；没开视觉时不取图。读不到抛 WebError。"""
    try:
        resp = await asyncio.wait_for(web._http.get(API + pid, timeout=config.SEARCH_TIMEOUT,
                                                    headers={"User-Agent": "tgrok-bot/1.0"}), config.SEARCH_TIMEOUT + 3)
        post = resp.json().get("tweet")
    except Exception as e:
        logger.warning("读取 X 帖子 %s 失败：%s", pid, type(e).__name__)
        raise web.WebError(t("x_failed")) from e
    if not post:
        raise web.WebError(t("x_not_found") if resp.status_code in (401, 404) else t("x_failed"))
    quote = post.get("quote")
    text = _describe(post)
    pictures = _pictures(post)
    if quote:
        text += "\n\n" + t("x_quote") + "\n" + _describe(quote)
        pictures += _pictures(quote)
    pictures = pictures[:config.MAX_IMAGES]
    text += "\n\n" + t("x_stats", likes=post.get("likes") or 0, reposts=post.get("retweets") or 0,
                       replies=post.get("replies") or 0, views=post.get("views") or 0)
    links = "\n\n" + t("page_images") + "\n" + "\n".join(f"- {u}" for u in pictures) if pictures else ""
    images = []
    if config.ENABLE_VISION:
        images = [u for u in await asyncio.gather(*(_picture(p) for p in pictures)) if u]
    logger.info("读取 X 帖子 %s：%d 字，附图 %d 张", pid, len(text), len(images))
    return text[:config.FETCH_CHAR_LIMIT - len(links)] + links, images
