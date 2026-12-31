"""群友发的文件：PDF、Word（docx）和文本类文件（txt、md、csv、代码……）转成文字，给 read_file 工具读。

文件只登记在内存里（按聊天和消息 id），有人问到才下载；重启后要对方重新发，或者引用那条消息提问。
图片、视频、音频文件归 media 管。
"""

import asyncio
import io
import logging
import time
import zipfile
from collections import OrderedDict
from xml.etree import ElementTree

from telegram import Message
from telegram.error import TelegramError

from . import llm, procs
from .i18n import t

# 在启动时导入：解析在 fork 出的子进程里跑（见 procs.run_killable）。没装时只是读不了 PDF
try:
    import pypdf
except ImportError:
    pypdf = None

logger = logging.getLogger(__name__)

MAX_BYTES = 20 * 1024 * 1024  # 官方 Bot API 只能下载 20MB 以内的文件
MAX_CHARS = 500_000  # 一个文件最多取出多少字
MAX_XML_BYTES = 50 * 1024 * 1024  # docx 正文解压后的上限，防压缩炸弹
PARSE_SECONDS = 20  # PDF 读到这么久就停，交出已经读到的页
PARSE_TIMEOUT = 30  # 解析进程的强杀时限
NAME_CHARS = 100
REFS_KEEP = 500
TEXTS_KEEP = 8  # 最近读过的文件留着文字，翻页和追问不用重新下载

_refs: "OrderedDict[tuple[int, int], dict]" = OrderedDict()  # key = (chat_id, message_id)
_texts: "OrderedDict[str, tuple[str, bool]]" = OrderedDict()  # key = file_unique_id


class FileError(Exception):
    """文件读不了；str(e) 是给模型看的原因。"""


def file_entry(m: Message) -> dict | None:
    """消息里的普通文件；不是文件，或者是图片、视频、音频时返回 None。"""
    doc = m.document
    if doc is None or m.animation or (doc.mime_type or "").startswith(("image/", "video/", "audio/")):
        return None
    name = " ".join((doc.file_name or "").split())[:NAME_CHARS] or t("file_unnamed")
    return {"file_id": doc.file_id, "uid": doc.file_unique_id, "name": name, "size": doc.file_size,
            "message_id": m.message_id}


def _too_large(entry: dict) -> bool:
    return bool(entry["size"]) and entry["size"] > MAX_BYTES


def note(entry: dict) -> str:
    """提问里给模型的说明：发了什么文件，用哪个编号读。"""
    if _too_large(entry):
        return t("file_too_large", name=entry["name"])
    if llm.adapter.supports_tool_loop:
        return t("file_readable", name=entry["name"], id=entry["message_id"])
    return t("file_unseen", name=entry["name"])


def register(bot, m: Message | None) -> None:
    entry = file_entry(m) if m is not None else None
    if entry is None:
        return
    key = (m.chat_id, m.message_id)
    _refs[key] = {**entry, "bot": bot}
    _refs.move_to_end(key)
    while len(_refs) > REFS_KEEP:
        _refs.popitem(last=False)


def readable(chat_id: int | None, msg_id: int) -> dict | None:
    return _refs.get((chat_id, msg_id))


# ---- 解析（PDF 和 docx 在独立进程里跑）：返回（文字, 状态），状态是空串、cut（没取全）或失败原因 ----

def _pdf(data: bytes) -> tuple[str, str]:
    reader = pypdf.PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        return "", "encrypted"
    deadline = time.monotonic() + PARSE_SECONDS
    parts, used, total = [], 0, len(reader.pages)
    for i, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        if text:
            parts.append(t("file_page", n=i) + "\n" + text)
            used += len(text)
        if i < total and (used >= MAX_CHARS or time.monotonic() > deadline):
            return "\n\n".join(parts), "cut"
    return "\n\n".join(parts), "" if parts else "scanned"


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _paragraph(p) -> str:
    out = []
    for node in p.iter():
        if node.tag == _W + "t":
            out.append(node.text or "")
        elif node.tag == _W + "tab":
            out.append("\t")
        elif node.tag in (_W + "br", _W + "cr"):
            out.append("\n")
    return "".join(out)


def _blocks(parent):
    """正文里的段落按顺序各占一行，表格一行占一行、单元格用竖线隔开。"""
    for child in parent:
        if child.tag == _W + "p":
            yield _paragraph(child)
        elif child.tag == _W + "tbl":
            for row in child.findall(_W + "tr"):
                yield " | ".join(" ".join(_blocks(cell)).strip() for cell in row.findall(_W + "tc"))
        else:
            yield from _blocks(child)


def _docx(data: bytes) -> tuple[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if "word/document.xml" not in z.namelist():
            return "", "unsupported"
        info = z.getinfo("word/document.xml")
        if info.file_size > MAX_XML_BYTES:
            return "", "unsupported"
        root = ElementTree.fromstring(z.read(info))
    return "\n".join(_blocks(root)), ""


def _parse(data: bytes) -> tuple[str, str]:
    return _docx(data) if data.startswith(b"PK\x03\x04") else _pdf(data)


def _decode(data: bytes) -> tuple[str, str]:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace"), ""
    if b"\0" not in data[:8192]:
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                return data.decode(encoding), ""
            except UnicodeDecodeError:
                continue
    return "", "unsupported"


async def load(entry: dict) -> tuple[str, bool]:
    """下载并取出文字，返回（文字, 是否没取全）；读不了抛 FileError。"""
    if entry["uid"] in _texts:
        _texts.move_to_end(entry["uid"])
        return _texts[entry["uid"]]
    if _too_large(entry):
        raise FileError(t("file_too_large", name=entry["name"]))
    t0 = time.monotonic()
    try:
        file = await entry["bot"].get_file(entry["file_id"])
        data = bytes(await file.download_as_bytearray())
    except TelegramError as e:
        raise FileError(t("file_failed", error=type(e).__name__)) from e
    is_pdf = b"%PDF-" in data[:1024]
    if is_pdf and pypdf is None:
        logger.warning("没装 pypdf，读不了 PDF")
        raise FileError(t("file_unsupported"))
    if is_pdf or data.startswith(b"PK\x03\x04"):
        result = await asyncio.to_thread(procs.run_killable, _parse, data, PARSE_TIMEOUT)
        if result is None:
            raise FileError(t("file_failed", error=t("file_broken")))
        text, state = result
    else:
        text, state = _decode(data)
    # PDF 的字体映射可能吐出半个代理对，原样放进请求会编码失败
    text = text.replace("\0", "").encode("utf-8", "replace").decode().strip()
    if state in ("encrypted", "scanned", "unsupported"):
        raise FileError(t("file_" + state))
    if not text:
        raise FileError(t("file_empty"))
    cut = state == "cut" or len(text) > MAX_CHARS
    _texts[entry["uid"]] = (text[:MAX_CHARS], cut)
    while len(_texts) > TEXTS_KEEP:
        _texts.popitem(last=False)
    logger.info("读取文件 %s：%d KB → %d 字，%.1fs", entry["name"], len(data) // 1024, len(text), time.monotonic() - t0)
    return _texts[entry["uid"]]


def clear() -> None:
    _refs.clear()
    _texts.clear()
