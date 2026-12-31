"""基础群管动作：禁言/全员禁言/名片/头衔/踢/拉黑/管理员/精华/头像/群名。

约定：方法只返回待发送的字符串（或 None 表无输出），不直接 send；
权限与事件终止由 main 层装饰器处理。target_id 有值时走 LLM/程序调用，
为空时从 @ 解析。
"""

import re

from astrbot.api import logger
from astrbot.core.message.components import Reply
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)

from ..config import PluginConfig
from ..data import QQAdminDB, QQAdminGlobalList, QQAdminListOps
from ..data.list_ops import (
    GLOBAL_SCOPE_NAME,
    STATUS_EXISTS,
    STATUS_GLOBAL_EXISTS,
    STATUS_INVALID,
    STATUS_UNSUPPORTED_LIST,
)
from ..utils import extract_image_url, format_time, get_ats, get_nickname, get_target_ids

_BLOCK_COMMAND_WORDS = {"拉黑", "群拉黑"}
_BLOCK_COMMAND_PREFIX = re.compile(r"^[/／]?(?:群拉黑|拉黑)(?=$|[@＠\[])")


def _strip_block_command_tokens(text: str) -> list[str]:
    """去掉命令词、@ 片段和引用 CQ 码，返回剩余文本词。"""
    tokens: list[str] = []
    for raw in str(text or "").split():
        token = raw.strip()
        if not token:
            continue
        token = _BLOCK_COMMAND_PREFIX.sub("", token).strip()
        if not token:
            continue
        if token in _BLOCK_COMMAND_WORDS:
            continue
        if token.startswith(("@", "＠")):
            continue
        if token.startswith(("[CQ:at", "[CQ:reply")):
            continue
        tokens.append(token)
    return tokens


def parse_block_command(
    event: AiocqhttpMessageEvent,
    target_id: str | int = "",
    list_name: str = "",
    programmatic: bool = False,
) -> tuple[list[str], str]:
    """解析 拉黑 指令，返回 (目标QQ列表, 名单名)。

    支持：拉黑 @群友 [名单名] / 拉黑 QQ号 [名单名]。
    - @ 优先作为目标；此时剩余文本整体作为名单名（名单名可以是纯数字）。
    - 没有 @ 时，第一个纯数字词作为目标 QQ，其余词拼成名单名；因此被踢出群无法 @ 时也能用。
    - programmatic=True（LLM 工具调用）直接使用传入的 target_id / list_name，不解析消息文本。
    """
    if programmatic and str(target_id or "").strip():
        target = str(target_id).strip()
        return ([target] if target.isdigit() else []), str(list_name or "").strip()

    ats = get_ats(event)
    message_text = str(getattr(event, "message_str", "") or "")
    tokens = _strip_block_command_tokens(message_text)

    if ats:
        name = " ".join(tokens).strip() or str(list_name or "").strip()
        return ats, name

    target = ""
    name_tokens: list[str] = []
    for token in tokens:
        if not target and token.isdigit():
            target = token
        else:
            name_tokens.append(token)
    return ([target] if target else []), " ".join(name_tokens).strip()


class NormalHandle:
    def __init__(
        self,
        config: PluginConfig,
        db: QQAdminDB,
        global_list: QQAdminGlobalList,
        list_ops: QQAdminListOps | None = None,
    ):
        self.cfg = config
        self.db = db
        self.global_list = global_list
        self.list_ops = list_ops or QQAdminListOps(config, db, global_list)

    async def set_group_ban(
        self,
        event: AiocqhttpMessageEvent,
        ban_time: int | str | None = None,
        target_id: str | int = "",
    ):
        group_config = self.db.get_group_snapshot(event.get_group_id())
        # 规范化禁言时长：None/非法值走随机时长
        if ban_time is not None:
            try:
                ban_time = int(str(ban_time).strip())
            except (TypeError, ValueError):
                ban_time = None
        if ban_time is None:
            ban_time = self.cfg.get_ban_time_with_range(group_config.get("random_ban_time"), None)
        else:
            ban_time = self.cfg.get_ban_time_with_range(group_config.get("random_ban_time"), ban_time)
        tids = [target_id] if target_id else get_target_ids(event)
        if not tids:
            return "未指定要禁言的用户"
        results = []
        for tid in tids:
            try:
                await event.bot.set_group_ban(
                    group_id=int(event.get_group_id()),
                    user_id=int(tid),
                    duration=ban_time,
                )
                results.append(f"用户[{tid}]已被禁言{ban_time}秒")
            except Exception as e:
                logger.warning(f"禁言用户{tid}失败: {e}")
                results.append(f"用户[{tid}]禁言失败")
        return "\n".join(results)

    async def set_group_whole_ban(self, event: AiocqhttpMessageEvent, enable: bool):
        await event.bot.set_group_whole_ban(group_id=int(event.get_group_id()), enable=enable)
        return "已开启全体禁言" if enable else "已关闭全体禁言"

    async def set_group_card(
        self,
        event: AiocqhttpMessageEvent,
        target_id: str | int = "",
        target_card: str | int = "",
    ):
        tids = ([target_id] if target_id else get_target_ids(event)) or [event.get_sender_id()]
        results = []
        for tid in tids:
            try:
                target_name = await get_nickname(event, user_id=tid)
                await event.bot.set_group_card(
                    group_id=int(event.get_group_id()),
                    user_id=int(tid),
                    card=str(target_card),
                )
                results.append(
                    f"已修改{target_name}的群昵称为【{target_card}】" if target_card else f"已清除{target_name}的群昵称"
                )
            except Exception as e:
                logger.warning(f"设置用户{tid}群昵称失败: {e}")
                results.append(f"用户[{tid}]群昵称设置失败")
        return "\n".join(results) if results else "未指定要设置群昵称的用户"

    async def set_group_special_title(
        self,
        event: AiocqhttpMessageEvent,
        target_id: str | int = "",
        special_title: str | int = "",
    ):
        if special_title and len(str(special_title)) > 6:
            return "头衔长度不能超过6个字符"
        tids = ([target_id] if target_id else get_target_ids(event)) or [event.get_sender_id()]
        results = []
        for tid in tids:
            try:
                target_name = await get_nickname(event, user_id=tid)
                await event.bot.set_group_special_title(
                    group_id=int(event.get_group_id()),
                    user_id=int(tid),
                    special_title=str(special_title),
                    duration=-1,
                )
                results.append(
                    f"已修改{target_name}的头衔为【{special_title}】" if special_title else f"已清除{target_name}的头衔"
                )
            except Exception as e:
                logger.warning(f"设置用户{tid}头衔失败: {e}")
                results.append(f"用户[{tid}]头衔设置失败")
        return "\n".join(results) if results else "未指定要设置头衔的用户"

    async def set_group_kick(self, event: AiocqhttpMessageEvent, target_id: str | int = ""):
        tids = [target_id] if target_id else get_target_ids(event)
        results = []
        for tid in tids:
            try:
                target_name = await get_nickname(event, user_id=tid)
                await event.bot.set_group_kick(
                    group_id=int(event.get_group_id()),
                    user_id=int(tid),
                    reject_add_request=False,
                )
                results.append(f"已将【{tid}-{target_name}】踢出本群")
            except Exception as e:
                logger.warning(f"踢出用户{tid}失败: {e}")
                results.append(f"用户[{tid}]踢出失败")
        return "\n".join(results) if results else "未指定要踢出的用户"

    @staticmethod
    def _format_block_result(
        tid: str,
        target_name: str,
        result: dict,
        kicked: bool,
        owner: str,
        gid: str,
    ) -> str:
        status = result.get("status")
        scope = result.get("scope", "default")
        name = result.get("name") or ""
        who = f"【{tid}-{target_name}】"

        if status == STATUS_INVALID:
            return f"用户[{tid}]不是有效的QQ号"
        if status == STATUS_UNSUPPORTED_LIST:
            msg = f"不支持自定义名单「{name}」，名单名请留空（当前群黑名单）或填写“全局”（全局黑名单）"
            return msg + ("（已踢出本群）" if kicked else "")
        if status == STATUS_GLOBAL_EXISTS:
            msg = f"该账号已被加入全局黑名单，无需重复添加：{who}"
            return msg + ("（已踢出本群）" if kicked else "")
        if status == STATUS_EXISTS:
            if scope == "global":
                msg = f"{who}已在全局黑名单中，无需重复添加"
            else:
                msg = f"{who}已在{'主群' if owner != gid else '本群'}黑名单中"
            return msg + ("（已踢出本群）" if kicked else "")

        if scope == "global":
            target_label = "全局黑名单"
        else:
            target_label = f"主群({owner})的黑名单" if owner != gid else "本群黑名单"

        if kicked:
            return f"已将{who}踢出本群并加入{target_label}"
        return f"已将{who}加入{target_label}（未能在群内踢出，可能已不在群）"

    async def set_group_block(
        self,
        event: AiocqhttpMessageEvent,
        target_id: str | int = "",
        list_name: str = "",
        programmatic: bool = False,
    ):
        """拉黑 @群友/QQ号 [全局]：踢出并写入黑名单。

        不填名单名：只写当前群（跟随主群则为主群）黑名单，不写全局黑名单（与「全局黑名单」开关无关）；
        填“全局”：写全局黑名单；不再支持其他自定义名单名。
        """
        tids, resolved_list = parse_block_command(
            event, target_id=target_id, list_name=list_name, programmatic=programmatic
        )
        if not tids:
            return "请指定要拉黑的用户，格式：拉黑 @群友 [全局] 或 拉黑 QQ号 [全局]"
        if resolved_list and resolved_list != GLOBAL_SCOPE_NAME:
            return (
                f"不支持自定义名单「{resolved_list}」，"
                "名单名请留空（当前群黑名单）或填写“全局”（全局黑名单）"
            )

        gid = str(event.get_group_id())
        owner = self.list_ops.owner_of(gid)
        results: list[str] = []
        for raw_tid in tids:
            tid = str(raw_tid).strip()
            if not tid.isdigit():
                results.append(f"用户[{tid}]不是有效的QQ号")
                continue
            target_name = tid
            try:
                target_name = await get_nickname(event, user_id=tid)
            except Exception:
                pass

            # 踢人尽力而为：对方已被踢出/不在群时踢出接口会失败，但拉黑名单仍应成功写入
            kicked = False
            try:
                await event.bot.set_group_kick(
                    group_id=int(gid),
                    user_id=int(tid),
                    reject_add_request=True,
                )
                kicked = True
            except Exception as e:
                logger.warning(f"踢出用户{tid}失败（仍继续写入黑名单）: {e}")

            try:
                result = await self.list_ops.add_to_block(gid, tid, resolved_list)
            except Exception as e:
                logger.warning(f"拉黑用户{tid}失败: {e}")
                results.append(f"用户[{tid}]拉黑失败：{e}")
                continue
            results.append(
                self._format_block_result(tid, target_name, result, kicked, owner, gid)
            )
        return "\n".join(results) if results else "未指定要拉黑的用户"

    async def set_group_admin(self, event: AiocqhttpMessageEvent, enable: bool):
        results = []
        for tid in get_target_ids(event):
            try:
                target_name = await get_nickname(event, user_id=tid)
                await event.bot.set_group_admin(group_id=int(event.get_group_id()), user_id=int(tid), enable=enable)
                msg = f"{target_name}已被设为管理员" if enable else f"{target_name}的管理员身份已被取消"
                results.append(msg)
            except Exception as e:
                logger.warning(f"操作用户{tid}管理员身份失败: {e}")
                results.append(f"用户[{tid}]管理员操作失败")
        return "\n".join(results) if results else "未指定要操作的用户"

    async def set_essence_msg(
        self,
        event: AiocqhttpMessageEvent,
        enable: bool,
        message_id: str | int = "",
    ):
        if not message_id:
            chain = event.get_messages()
            first_seg = chain[0] if chain else None
            if not isinstance(first_seg, Reply):
                return "未指定要设置精华的消息"
            message_id = first_seg.id
        if enable:
            await event.bot.set_essence_msg(message_id=int(message_id))
            return "已设为精华消息"
        else:
            await event.bot.delete_essence_msg(message_id=int(message_id))
            return "已取消精华消息"

    @staticmethod
    def _flatten_essence_content(content) -> str:
        """把 NapCat 的 content 段数组或 go-cqhttp 的纯文本压成一行摘要。"""
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, dict):
            return str(content.get("text", "")).strip()
        if not isinstance(content, list):
            return ""

        parts: list[str] = []
        for seg in content:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get("type")
            data = seg.get("data") or {}
            if seg_type == "text":
                parts.append(str(data.get("text", "")))
            elif seg_type == "image":
                parts.append("[图片]")
            elif seg_type == "at":
                parts.append(f"@{data.get('qq', '')}")
            elif seg_type in {"face", "mface"}:
                parts.append("[表情]")
        return "".join(parts).strip()

    async def get_essence_msg_list(self, event: AiocqhttpMessageEvent):
        """查看群精华"""
        essence_data = await event.bot.get_essence_msg_list(group_id=int(event.get_group_id()))
        if isinstance(essence_data, dict):
            essence_data = essence_data.get("data") or []
        if not isinstance(essence_data, list) or not essence_data:
            return "没有群精华消息"

        lines: list[str] = []
        for idx, item in enumerate(essence_data, 1):
            if not isinstance(item, dict):
                continue
            nickname = item.get("sender_nick") or item.get("sender_id") or "未知"
            meta = [f"{idx}. {nickname}"]
            if ts := item.get("sender_time") or item.get("operator_time"):
                try:
                    meta.append(format_time(int(ts)))
                except (TypeError, ValueError):
                    pass
            if message_id := item.get("message_id"):
                meta.append(f"ID:{message_id}")
            lines.append(" ".join(meta))
            summary = self._flatten_essence_content(item.get("message") or item.get("content"))
            if summary:
                lines.append(f"   {summary[:200]}")
        return "\n".join(lines) if lines else "没有群精华消息"

    async def set_group_portrait(self, event: AiocqhttpMessageEvent, image_url: str | None = None):
        image_url = image_url or extract_image_url(chain=event.get_messages())
        if not image_url:
            return "未获取到新头像"
        await event.bot.set_group_portrait(
            group_id=int(event.get_group_id()),
            file=image_url,
        )
        return "群头像已更新"

    async def set_group_name(self, event: AiocqhttpMessageEvent, group_name: str | int | None = None):
        if not group_name:
            return "未输入新群名"
        await event.bot.set_group_name(group_id=int(event.get_group_id()), group_name=str(group_name))
        return f"本群群名更新为：{group_name}"
