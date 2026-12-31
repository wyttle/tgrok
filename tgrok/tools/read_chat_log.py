"""read_chat_log：按时间段把群聊记录从头到尾翻出来，用来总结聊了什么（按关键词找原话用 recall）。"""

from datetime import datetime, timedelta

from .. import config, memory
from ..i18n import phrases, t
from ..memory import store
from . import Outcome, Tool, failed

PAGE_CHARS = 24_000
MAX_PAGES = 6  # 一段时间最多给模型几页，再多就请它缩小范围
MAX_DAYS = 7
TEXT_CHARS = 500  # 单条消息的字数上限
REPLY_CHARS = 300  # bot 自己的回复只留开头
RUN_SECONDS = 600  # 同一个人隔了这么久再说话，重新标出时间和名字


def _moment(value, end_of_day: bool = False) -> datetime:
    """模型给的本地时间；只写日期时按当天零点算，作为结束时间则算到当天结束。"""
    raw = str(value).strip()
    when = datetime.fromisoformat(raw)
    if when.tzinfo is None:
        when = when.replace(tzinfo=config.BOT_TZ)
    return when + timedelta(days=1) if end_of_day and len(raw) <= 10 else when


def _pages(messages: list[store.Message]) -> list[str]:
    """按天分节，一个人连着说的几条只标一次时间和名字；每页开头都重新标出日期和说话人。"""
    pages: list[str] = []
    lines: list[str] = []
    size, day, speaker, last = 0, None, None, 0.0
    for m in messages:
        when = datetime.fromtimestamp(m.ts, config.BOT_TZ)
        text = " ".join(m.text.split())[:REPLY_CHARS if m.kind == "reply" else TEXT_CHARS]
        if size + len(text) > PAGE_CHARS and lines:
            pages.append("\n".join(lines))
            lines, size, day, speaker = [], 0, None, None
        added = []
        if when.date() != day:
            day, speaker = when.date(), None
            added.append(f"== {day} {phrases('weekday')[when.weekday()]} ==")
        who = None if m.kind == "reply" else m.who
        if speaker == (who,) and m.ts - last < RUN_SECONDS:
            added.append("  " + text)
        elif who is None:
            added.append(t("recall_reply_line", when=f"{when:%H:%M}", text=text))
        else:
            added.append(t("recall_line", when=f"{when:%H:%M}", who=who, text=text))
        speaker, last = (who,), m.ts
        lines += added
        size += sum(len(line) + 1 for line in added)
    return pages + ["\n".join(lines)] if lines else pages


class ReadChatLogTool(Tool):
    name = "read_chat_log"
    description = (
        "Read this chat's messages from a time range in order, to summarize what was discussed or catch someone up. "
        "Returns one page and the page count; request the remaining pages together in the next round. "
        "To find a specific earlier remark, use recall instead."
    )
    parameters = {
        "type": "object",
        "properties": {
            "start": {"type": "string", "description": (
                "Local start time, 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD'. Default: today 00:00.")},
            "end": {"type": "string", "description": (
                "Local end time, same format; a bare date includes that whole day. Default: now.")},
            "page": {"type": "integer", "description": "Page number, default 1. Keep start and end the same between pages."},
        },
    }

    def enabled(self) -> bool:
        return config.MEMORY_ENABLED

    def prompt_note(self) -> str:
        return t("chat_log_prompt", days=MAX_DAYS)

    def label(self, args: dict) -> str:
        span = " ~ ".join(str(args[k])[:16] for k in ("start", "end") if args.get(k))
        return t("tool_chat_log", span=span or t("chat_log_today"))

    def batch_label(self, args_list: list[dict]) -> str | None:
        return self.label(args_list[0]) if len({(a.get("start"), a.get("end")) for a in args_list}) == 1 else None

    async def run(self, args: dict, chat_id: int | None) -> Outcome:
        now = datetime.now(config.BOT_TZ)
        try:
            start = _moment(args["start"]) if args.get("start") \
                else now.replace(hour=0, minute=0, second=0, microsecond=0)
            end = min(_moment(args["end"], end_of_day=True), now) if args.get("end") else now
            page = max(1, int(args.get("page") or 1))
        except (TypeError, ValueError):
            return failed(t("chat_log_bad_time"))
        if start >= end:
            return failed(t("chat_log_bad_time"))
        if end - start > timedelta(days=MAX_DAYS):
            return failed(t("chat_log_too_long", days=MAX_DAYS))
        messages = store.messages_between(chat_id, start.timestamp(), end.timestamp()) if chat_id is not None else []
        # 没开旁听的群只存了和 bot 的问答，不说清楚的话模型会当成群里就聊了这些
        partial = t("chat_log_partial") if chat_id is not None and chat_id < 0 and not memory.is_observed(chat_id) else ""
        if not messages:
            return Outcome(t("chat_log_none") + partial, True, t("res_found", n=0))
        pages = _pages(messages)
        if page > min(len(pages), MAX_PAGES):
            return failed(t("chat_log_no_page", n=len(pages), limit=MAX_PAGES))
        head = t("chat_log_head", start=f"{start:%Y-%m-%d %H:%M}", end=f"{end:%Y-%m-%d %H:%M}", n=len(messages),
                 page=page, pages=len(pages))
        if len(pages) > MAX_PAGES:
            head += t("chat_log_over", limit=MAX_PAGES)
        return Outcome(head + partial + "\n" + pages[page - 1], True, t("res_found", n=len(messages)))
