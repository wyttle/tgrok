"""read_file：读群友发的 PDF、Word 和文本文件，长文件分段读。"""

from .. import files
from ..i18n import t
from . import Outcome, Tool, failed, human_chars

PART_CHARS = 20_000  # 一次给模型多少字
MAX_PARTS = 4  # 一轮最多读几段


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read the text of a file someone sent in this chat: PDF, Word (.docx), or any text file (txt, md, csv, json, "
        f"source code, logs). Returns up to {PART_CHARS} characters from start and says where to continue. For a long "
        f"file you can request several parts in one round (at most {MAX_PARTS})."
    )
    parameters = {
        "type": "object",
        "properties": {
            "file_id": {"type": "integer", "description": "The file_id in the message note, or the number after # in [file #<id>]."},
            "start": {"type": "integer", "description": "Character position to read from; default 0."},
        },
        "required": ["file_id"],
    }

    def prompt_note(self) -> str:
        return t("read_file_prompt")

    def label(self, args: dict) -> str:
        return t("tool_read_file", id=args.get("file_id") or "?")

    async def run_batch(self, args_list: list[dict], chat_id: int | None) -> list[Outcome]:
        # 依次执行：同一个文件的几段只下载、解析一次
        return ([await self.run(args, chat_id) for args in args_list[:MAX_PARTS]]
                + [failed(t("file_too_many_parts", n=MAX_PARTS))] * (len(args_list) - MAX_PARTS))

    async def run(self, args: dict, chat_id: int | None) -> Outcome:
        try:
            entry = files.readable(chat_id, int(args.get("file_id")))
            start = max(0, int(args.get("start") or 0))
        except (TypeError, ValueError):
            return failed(t("search_bad_args"))
        if entry is None:
            return failed(t("file_unknown"))
        try:
            text, cut = await files.load(entry)
        except files.FileError as e:
            return failed(str(e))
        part = text[start:start + PART_CHARS]
        if not part:
            return failed(t("file_past_end", total=len(text)))
        end = start + len(part)
        tail = t("file_more", next=end) if end < len(text) else t("file_cut") if cut else ""
        head = t("file_part", name=entry["name"], start=start, end=end, total=len(text))
        return Outcome("\n\n".join(p for p in (head, part, tail) if p), True, t("res_chars", k=human_chars(len(part))))
