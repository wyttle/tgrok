"""一次回复的生成：模型轮次循环（重试、备用模型、工具调用）和取消按钮。

显示交给 bubble.Bubble，工具交给 tools；这里只管「问模型 → 执行工具 → 再问」的流程。
"""

import asyncio
import html
import logging
import time
from collections.abc import Callable
from itertools import count

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from . import captions, config, llm, logs, prompt, tools, usage
from .tools import generate_image, send_image
from .bubble import Bubble
from .i18n import phrases, t
from .tg_auth import is_admin

logger = logging.getLogger(__name__)

_gen_count = count(1)
# 正在生成的回复：gen_id → (任务, 提问者 id, 叫停调研的开关)，供气泡上的按钮定位
active_generations: dict[int, tuple[asyncio.Task, int, tools.StopSwitch]] = {}


def _stage_line(round_idx: int) -> str:
    """第 N 轮生成对应的阶段文案（首轮「思考中」，拿到工具结果后「根据结果继续思考」），超出取最后一档。"""
    stages = phrases("thinking_stages")
    return stages[min(round_idx, len(stages) - 1)]


def _markup(gen_id: int, switch: tools.StopSwitch) -> InlineKeyboardMarkup:
    """气泡上的按钮：取消；调研在跑时多一个「别查了，直接答」。"""
    row = [InlineKeyboardButton(t("btn_cancel"), callback_data=f"c:{gen_id}")]
    if switch.armed:
        row.insert(0, InlineKeyboardButton(t("btn_stop_research"), callback_data=f"s:{gen_id}"))
    return InlineKeyboardMarkup([row])


def _without_vendor_extras(history: list[dict]) -> list[dict]:
    """去掉工具调用上的厂商扩展字段（思考签名、加密推理条目等）。
    这些字段只有产生它们的那个模型/协议认得，交给另一个后端可能直接 400。"""
    out = []
    for m in history:
        if m.get("tool_calls") and any("extra_content" in c for c in m["tool_calls"]):
            m = {**m, "tool_calls": [{k: v for k, v in c.items() if k != "extra_content"}
                                     for c in m["tool_calls"]]}
        out.append(m)
    return out


def _adapt(working: list[dict], before, after) -> list[dict]:
    """对话交给另一个模型前的改造：去掉厂商扩展字段；两边是否走工具循环不同时，系统提示词里的工具说明也跟着换。"""
    working = _without_vendor_extras(working)
    if working and working[0]["role"] == "system" and before.supports_tool_loop != after.supports_tool_loop:
        working[0] = {"role": "system", "content": prompt.system_prompt(after.supports_tool_loop)}
    return working


class _Models:
    """本条回复用的模型：主模型出错且还没输出时，剩下的轮次整条换成备用模型。
    note 是回复末尾说明换了备用模型的附注（只显示，不进历史）。"""

    def __init__(self):
        self.adapter = llm.adapter
        self.fallback = llm.fallback_adapter
        self.using_fallback = False
        self.note = ""

    def can_switch(self) -> bool:
        return self.fallback is not None and not self.using_fallback

    def switch(self, working: list[dict]) -> list[dict]:
        """换成备用模型，返回改造过的对话。"""
        before, self.adapter, self.using_fallback = self.adapter, self.fallback, True
        self.note = "\n\n" + t("fallback_note", model=getattr(self.adapter, "model", ""))
        return _adapt(working, before, self.adapter)


def _tool_schemas(models: _Models, round_idx: int) -> list[dict] | None:
    # 最后一轮不挂工具，强制模型输出正文，防止无限连环调用工具
    if models.adapter.supports_tool_loop and round_idx < config.SEARCH_MAX_ROUNDS:
        return tools.schemas()
    return None


async def _call_model(models: _Models, working: list[dict], round_idx: int,
                      bubble: Bubble) -> tuple[llm.RoundResult, list[dict], list[dict] | None]:
    """一轮模型调用。零输出断流重试一次；主模型出错且这轮还没输出时换备用模型（备用模型只试一次）；
    已有正文后断流按完成处理；429 不重试。返回（结果, 可能改造过的对话, 这轮挂的工具）。"""
    schemas = _tool_schemas(models, round_idx)
    for attempt in range(2):
        out_before = bubble.output_len()
        t0 = time.monotonic()
        model = getattr(models.adapter, "model", "")
        try:
            result = await models.adapter.run_round(working, schemas, bubble.on_text)
            break
        except Exception as e:
            elapsed = time.monotonic() - t0
            if bubble.output_len() != out_before:
                # 正文已经到手、流在收尾阶段被上游掐断：按完成处理而非失败
                logger.warning("模型流中断但正文已到手（第 %d 轮，%.1fs，%s），按完成处理",
                               round_idx + 1, elapsed, type(e).__name__)
                result = llm.RoundResult(content=bubble.segment)
                break
            usage.record("reply", model, 0, 0, elapsed, ok=False)
            if models.can_switch():
                logger.warning("主模型 %s 调用失败（第 %d 轮，%.1fs，%s: %.200s），切换备用模型 %s",
                               model, round_idx + 1, elapsed, type(e).__name__, e,
                               getattr(models.fallback, "model", ""))
                working = models.switch(working)
                schemas = _tool_schemas(models, round_idx)
                if not bubble.has_text:
                    await bubble.set_stage(t("fallback_stage"))
                continue
            if attempt or llm.is_quota_error(e):
                raise
            logger.warning("模型流中断且本轮无输出（第 %d 轮，%.1fs，%s），重试一次",
                           round_idx + 1, elapsed, type(e).__name__)
            await asyncio.sleep(1.5)
    secs = time.monotonic() - t0
    usage.record("reply", model, result.usage.input, result.usage.output, secs)
    req = logs.current()
    if req is not None:
        req.rounds += 1
    names = [c["name"] or "?" for _, c in sorted(result.calls.items())]
    logger.info("第 %d 轮 %.1fs：正文 %d 字%s%s", round_idx + 1, secs, len(result.content),
                f"，调用 {', '.join(names)}" if names else "",
                f"，引用 {len(result.citations)} 条" if result.citations else "")
    return result, working, schemas


FINDINGS_CHARS = 12000  # 没写出回答时留给追问的工具结果总字数


async def _answer_now(models: _Models, working: list[dict], bubble: Bubble) -> None:
    """轮次跑完还没有正文（空返回，或者在不挂工具的最后一轮还想调工具）：加一句「直接根据已有资料作答」
    再问一次；还是没有就换备用模型再问一次。"""
    nudge = {"role": "user", "content": t("answer_now")}
    for _ in range(2):
        logger.warning("%s 没有写出正文，要求它根据已有资料直接作答", getattr(models.adapter, "model", ""))
        await _call_model(models, working + [nudge], config.SEARCH_MAX_ROUNDS, bubble)
        if bubble.has_text or not models.can_switch():
            return
        working = models.switch(working)


async def _generate(history: list[dict], bubble: Bubble, chat_id: int, models: _Models,
                    findings: list[dict]) -> str:
    """跑模型轮次直到出终稿（正文留在 bubble 里），返回最后一版被丢弃的草稿。
    工具消息只追加到副本，调用方的 history 保持干净；工具结果同时收进 findings，没写出回答时留给追问。"""
    working = list(history)
    citations: list[dict] = []
    draft = ""
    for round_idx in range(config.SEARCH_MAX_ROUNDS + 1):
        if round_idx and not bubble.has_text:
            await bubble.set_stage(_stage_line(round_idx))
        result, working, schemas = await _call_model(models, working, round_idx, bubble)
        if result.citations:
            citations = result.citations
        if not result.calls or not schemas:
            break
        if bubble.has_text:
            draft = bubble.take_draft()
        assistant_msg = llm.assistant_tool_call_msg(result.calls, result.content)
        req = logs.current()
        if req is not None:
            req.tools.extend(c["function"]["name"] for c in assistant_msg["tool_calls"])
        plan = tools.plan_round(assistant_msg["tool_calls"], chat_id)
        # 执行期间撤下底部状态行，完成后挂上结果行，下一轮的思考阶段行再顶上
        bubble.progress.extend(plan.lines)
        bubble.stage = None
        await bubble.show_progress()
        working.append(assistant_msg)
        results = await plan.execute()
        working.extend(results)
        findings.extend(m for m in results if m.get("role") == "tool")
    if not bubble.has_text and not draft:
        await _answer_now(models, working, bubble)
    if citations and bubble.has_text:
        # Gemini 原生 grounding 的引用附在正文末尾
        links = "\n".join(f'<a href="{html.escape(c["uri"])}">{html.escape(c["title"] or c["uri"], quote=False)}</a>'
                          for c in citations[:5])
        bubble.segment += "\n\n" + t("sources") + "\n" + links
    return draft


def _kept_history(history: list[dict], findings: list[dict]) -> list[dict]:
    """没写出回答时留给追问的对话：原来的对话 + 一条 assistant 消息，里面是这次工具查到的资料（纯文本）。"""
    parts, used = [], 0
    for m in findings:
        part = f"[{m.get('name') or 'tool'}]\n{m.get('content') or ''}"[: FINDINGS_CHARS - used]
        parts.append(part)
        used += len(part)
        if used >= FINDINGS_CHARS:
            break
    return history + [{"role": "assistant", "content": t("findings_kept_history", findings="\n\n".join(parts))}]


Keep = Callable[[list[int], list[dict]], None]


async def _fail(bubble: Bubble, text: str, history: list[dict], findings: list[dict], keep: Keep | None) -> None:
    """报错或空回复。这次已经用工具查到了东西时不白查：提示回复这条消息就能接着答，并把资料交给 keep 存下。"""
    if findings and keep is not None:
        notice_id = await bubble.show_error(text + "\n" + t("findings_kept_notice"))
        if notice_id is not None:
            keep([notice_id], _kept_history(history, findings))
            logger.info("没写出回答，%d 条工具结果已留给追问（消息 %s）", len(findings), notice_id)
            return
    await bubble.show_error(text)


async def stream_reply(msg: Message, history: list[dict], keep: Keep | None = None) -> tuple[list[int], str]:
    """生成回复并在 Telegram 上流式显示。

    返回（承载回复的全部消息 id, 完整回复文本）——长回复分段时每一段都能被回复追问；
    失败、取消或空回复时已就地提示，返回 ([], "")。失败或空回复前工具已经查到东西时，
    调用 keep(提示消息 id, 带上这些资料的对话)，群友回复那条提示就能接着答。
    """
    gen_id = next(_gen_count)
    task = asyncio.current_task()
    requester = msg.from_user.id if msg.from_user else 0
    switch = tools.StopSwitch()
    if task is not None:
        active_generations[gen_id] = (task, requester, switch)
    bubble = Bubble(msg, lambda: _markup(gen_id, switch), abort=task.cancel if task is not None else (lambda: None))
    bubble.open(_stage_line(0))
    models = _Models()
    images: list[send_image.Image] = []
    findings: list[dict] = []
    token = send_image.outbox.set(images)  # send_image、generate_image 把要发的图攒到这里，正文定稿后再发
    attached_token = generate_image.attached.set(generate_image.attached_images(history))
    requester_token = generate_image.requester.set(requester)
    switch_token = tools.stop_switch.set(switch)
    try:
        try:
            draft = await _generate(history, bubble, msg.chat_id, models, findings)
            await bubble.stop()
        except asyncio.CancelledError:
            # 提问者或管理员点了取消按钮（或占位消息发不出去）
            if task is not None and hasattr(task, "uncancel"):
                task.uncancel()
            await bubble.stop()
            if not bubble.placeholder_failed:
                logger.info("生成已被用户取消")
                await bubble.show_cancelled()
            return [], ""
        except Exception as e:
            logger.exception("调用模型失败")
            await bubble.stop()
            await _fail(bubble, t("llm_quota") if llm.is_quota_error(e) else t("llm_failed"), history, findings, keep)
            return [], ""
        finally:
            bubble.stop_ticker()
        if images and not draft:
            draft = t("images_only_reply")  # 模型只发了图没写字：气泡里留一句，别显示成空回复
        if not bubble.has_text and not draft and findings:
            await _fail(bubble, t("empty_reply"), history, findings, keep)
            return [], ""
        # 换了备用模型就在回复末尾注明；提示只用于显示，不进对话历史
        ids, answer = await bubble.finish(models.note, draft)
        if ids and images:
            photos = await bubble.send_images(images)
            if photos:  # 记进对话历史：追问时模型知道自己发过哪些图、能按编号接着改；回复图片那条消息也能接着聊
                for photo in photos:
                    captions.register(msg.get_bot(), photo)
                ids = ids + [p.message_id for p in photos]
                answer += "\n\n" + t("images_sent_note", n=len(photos), captions="；".join(
                    f"#{p.message_id} {i.caption or i.source}" for p, i in zip(photos, images)))
        return ids, answer
    finally:
        send_image.outbox.reset(token)
        generate_image.attached.reset(attached_token)
        generate_image.requester.reset(requester_token)
        tools.stop_switch.reset(switch_token)
        active_generations.pop(gen_id, None)


async def _answer_callback(q, text: str | None = None) -> None:
    try:
        await q.answer(text)
    except BadRequest as e:
        error = str(e).lower()
        if "query is too old" not in error and "query id is invalid" not in error:
            raise


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """气泡上按钮的回调，仅提问者本人或管理员可用。c:取消整条回复（cancel 生成任务）；
    s:叫停正在跑的调研，模型用已经查到的资料接着作答。"""
    q = update.callback_query
    if q is None or not q.data:
        return
    try:
        gen_id = int(q.data.split(":", 1)[1])
    except (IndexError, ValueError):
        await _answer_callback(q)
        return
    entry = active_generations.get(gen_id)
    if entry is None:
        await _answer_callback(q, t("cancel_gone"))
        return
    task, owner, switch = entry
    user = q.from_user
    if user is None or (user.id != owner and not is_admin(user.id)):
        await _answer_callback(q, t("cancel_denied"))
        return
    if q.data.startswith("s:"):
        stopped = switch.press()
        if stopped:
            logger.info("用户叫停了调研")
        await _answer_callback(q, t("stop_done" if stopped else "stop_gone"))
        return
    task.cancel()
    await _answer_callback(q, t("cancel_done"))
