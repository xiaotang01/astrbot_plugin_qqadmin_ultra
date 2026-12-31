import time

from aiocqhttp import CQHttp
from astrbot.api import logger
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)

from ...config import PluginConfig
from ...data import QQAdminDB, QQAdminGlobalList, QQAdminListOps
from ...utils import (
    extract_message_id,
    get_nickname,
    parse_cq_to_chain,
)
from .review import JoinReviewer
from .state import JoinState


def _nonneg_int(value) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def leave_block_grace_seconds(hours, minutes, seconds) -> int:
    """退群拉黑宽限总秒数：时/分/秒分别取非负整数相加；0 表示退群立即拉黑。"""
    return _nonneg_int(hours) * 3600 + _nonneg_int(minutes) * 60 + _nonneg_int(seconds)


def format_duration(seconds: int) -> str:
    """把秒数格式化为“X小时Y分钟Z秒”，用于退群通知。"""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours}小时")
    if minutes:
        parts.append(f"{minutes}分钟")
    if secs or not parts:
        parts.append(f"{secs}秒")
    return "".join(parts)


class JoinEvents:
    """进群事件监听：入群申请审核、退群、欢迎与禁言。"""

    def __init__(
        self,
        config: PluginConfig,
        db: QQAdminDB,
        global_list: QQAdminGlobalList,
        group_cache,
        state: JoinState,
        reviewer: JoinReviewer,
        list_ops: QQAdminListOps | None = None,
    ):
        self.cfg = config
        self.db = db
        self.global_list = global_list
        self._group_cache = group_cache
        self.state = state
        self.reviewer = reviewer
        self.list_ops = list_ops or QQAdminListOps(config, db, global_list)

    async def _get_group_name(self, gid: str) -> str:
        if self._group_cache:
            try:
                group = await self._group_cache.get_group(gid)
                name = group.get("group_name", "")
                if name:
                    return name
            except Exception:
                pass
        return gid

    async def _send_admin(self, client: CQHttp, message: str) -> list[str]:
        """向bot管理员私聊发送消息，返回已发送消息的消息ID列表。"""
        sent_ids: list[str] = []
        for admin_id in self.cfg.admins_id:
            try:
                result = await client.send_private_msg(user_id=int(admin_id), message=message)
                mid = extract_message_id(result)
                if mid:
                    sent_ids.append(mid)
            except Exception as e:
                logger.error(f"无法发送消息给bot管理员：{e}")
        return sent_ids

    async def event_monitoring(self, event: AiocqhttpMessageEvent):
        """监听进群/退群事件：按事件类型派发到三个命名分支。"""
        raw = getattr(event.message_obj, "raw_message", None)
        if not isinstance(raw, dict):
            logger.debug(f"event_monitoring 忽略非 dict raw_message: {type(raw)}")
            return

        gid: str = str(raw.get("group_id", ""))
        client = event.bot
        uid: str = str(raw.get("user_id", ""))

        # 群请求事件：add 主动申请入群；invite 群内成员邀请他人入群
        if raw.get("post_type") == "request" and raw.get("request_type") == "group":
            if raw.get("sub_type") == "add":
                await self._on_join_request(event, raw, gid, uid, client)
            elif raw.get("sub_type") == "invite":
                await self._on_invite_request(event, raw, gid, uid, client)
            else:
                logger.debug(f"忽略未知群请求: gid={gid} uid={uid} sub_type={raw.get('sub_type')}")
        # 主动退群事件
        elif (
            raw.get("post_type") == "notice"
            and raw.get("notice_type") == "group_decrease"
            and raw.get("sub_type") == "leave"
        ):
            await self._on_leave(event, gid, uid)
        # 进群欢迎、禁言
        elif raw.get("notice_type") == "group_increase" and uid != event.get_self_id():
            await self._on_increase(event, gid, uid, client)

    async def _on_join_request(self, event: AiocqhttpMessageEvent, raw: dict, gid: str, uid: str, client):
        # 进群审核总开关
        if not await self.db.get(gid, "join_switch"):
            logger.debug(f"进群审核未开启，跳过: gid={gid} uid={uid}")
            return
        comment = raw.get("comment")
        flag = raw.get("flag", "")
        # 登记本次申请，用于多群同时申请判定
        self.state.register_application(uid, gid, flag, await self._get_group_name(gid))
        try:
            info = await client.get_stranger_info(user_id=int(uid)) or {}
        except Exception as e:
            logger.warning(f"获取申请人 {uid} 资料失败，转人工审核: {e}")
            info = {}
        nickname = info.get("nickname") or "未知昵称"
        level = None if info.get("isHideQQLevel") else (info.get("qqLevel") or info.get("level"))
        if level is not None:
            try:
                level = int(level)
            except (TypeError, ValueError):
                level = None

        # 判断是否通过（满群时直接拒绝，白名单也不放行）
        approve, reason, code = await self.reviewer.should_approve(gid, uid, comment, level, client=client)
        logger.debug(f"进群判定: gid={gid} uid={uid} approve={approve} code={code} reason={reason}")
        # 清理缓存
        if approve is True:
            self.state.clear_fail(f"{gid}_{uid}")

        await self._apply_and_notify(
            event, client, gid, uid, nickname, flag, comment, level, approve, reason, code
        )

    async def _on_invite_request(self, event: AiocqhttpMessageEvent, raw: dict, gid: str, uid: str, client):
        """群内成员邀请他人入群（OneBot 群请求 sub_type=invite）。

        判定只由“被邀请入群自动同意”开关决定：开启等同命中白词直接同意，关闭走人工审核；
        邀请人必在群内、bot 也在群内，通知走与其他进群事件相同的 admin_audit 路径。
        """
        if not await self.db.get(gid, "join_switch"):
            logger.debug(f"进群审核未开启，跳过群邀请: gid={gid} uid={uid}")
            return
        comment = raw.get("comment")
        flag = str(raw.get("flag", ""))
        try:
            info = await client.get_stranger_info(user_id=int(uid)) or {}
        except Exception as e:
            logger.warning(f"获取邀请人 {uid} 资料失败: {e}")
            info = {}
        nickname = info.get("nickname") or "未知昵称"

        if await self.db.get(gid, "join_invite_auto", True):
            # 与命中白词同路：自动同意，命中免通知配置时同样不打扰
            approve, reason, code = True, "被邀请入群", "white_word"
        else:
            approve, reason, code = None, "人工审核", "manual"
        await self._apply_and_notify(
            event,
            client,
            gid,
            uid,
            nickname,
            flag,
            comment,
            None,
            approve,
            reason,
            code,
            sub_type="invite",
            title="群邀请",
        )

    async def _apply_and_notify(
        self,
        event: AiocqhttpMessageEvent,
        client: CQHttp,
        gid: str,
        uid: str,
        nickname: str,
        flag: str,
        comment,
        level: int | None,
        approve: bool | None,
        reason: str,
        code: str,
        sub_type: str = "add",
        title: str = "进群申请",
    ):
        """按判定结果落定群请求并发送通知（主动申请与群邀请共用）。

        sub_type 必须与请求事件一致：主动申请用 add，邀请入群用 invite，
        写错会被协议端判为无效请求。
        """
        # 自动审核
        if approve is not None:
            try:
                await client.set_group_add_request(
                    flag=flag,
                    sub_type=sub_type,
                    approve=approve,
                    reason="" if approve else reason,
                )
                # 自动落定后清除跨群申请记录（转人工的保留，继续阻拦其他群申请）
                self.state.drop_application(uid, gid)
                # 命中免通知类型时不发送通知（按结果代号判定，与展示文案解耦；自动批准/驳回均适用）
                silent = await self.db.get(
                    gid,
                    "join_silent_reasons",
                    ["full", "pending_full", "allow", "white_word", "block", "empty_msg"],
                )
                silent = set(silent or [])
                if code in silent:
                    return
                approve_msg = f"自动{'批准' if approve else '驳回'}，{reason}"
            except Exception as e:
                logger.warning(f"set_group_add_request failed: {e}")
                return
        else:
            approve_msg = reason

        # 生成并发送通知
        group_name = await self._get_group_name(gid)
        tip = "批准/驳回" if approve is None else "自动审核"
        name_label = "邀请人" if sub_type == "invite" else "昵称"
        notice = f"【{title}-{tip}】\n群：{group_name}\n{name_label}：{nickname}\nQQ：{uid}\nflag：{flag}"
        if level is not None:
            notice += f"\n等级：{level}"
        # 验证消息首尾的空白/换行只会影响排版，拼入前先清理，避免与分隔 \n 叠出空行
        if comment_text := str(comment).strip() if comment else "":
            notice += f"\n{comment_text}"
        if approve_msg:
            notice += f"\n处理结果：{approve_msg}"

        group_config = self.db.get_group_snapshot(gid)
        sent_ids: list[str] = []
        if group_config.get("admin_audit", self.cfg.admin_audit):
            sent_ids = await self._send_admin(client, notice)
        else:
            result = await event.send(event.plain_result(notice))
            mid = extract_message_id(result)
            if mid:
                sent_ids.append(mid)
        for mid in sent_ids:
            try:
                platform_id = event.get_platform_id()
            except Exception:
                platform_id = None
            self.state.track_pending(
                mid,
                gid,
                uid,
                nickname,
                flag,
                platform_id,
                comment if isinstance(comment, str) else None,
                sub_type=sub_type,
            )

    async def _on_leave(self, event: AiocqhttpMessageEvent, gid: str, uid: str):
        owner = self.list_ops.owner_of(gid)
        should_block = bool(await self.db.get(owner, "leave_block", False))
        should_notify = bool(await self.db.get(owner, "leave_notify", False))
        did_block = False
        skipped_by_grace = False
        grace_seconds = 0
        if should_block:
            allow_ids = await self.list_ops.resolve_allow(gid)
            if uid not in allow_ids:
                grace_seconds = leave_block_grace_seconds(
                    await self.db.get(owner, "leave_block_after_hours", 0),
                    await self.db.get(owner, "leave_block_after_minutes", 0),
                    await self.db.get(owner, "leave_block_after_seconds", 0),
                )
                joined_at = self.state.join_time(gid, uid)
                stayed = (time.time() - joined_at) if joined_at is not None else None
                # 宽限为 0：退群立即拉黑；宽限 > 0：入群已满宽限才退群则不拉黑。
                # 没有入群时间记录（无法确认已满宽限）时保持旧行为，照常拉黑。
                if grace_seconds > 0 and stayed is not None and stayed >= grace_seconds:
                    skipped_by_grace = True
                else:
                    await self.reviewer.add_to_block(gid, uid)
                    did_block = True
        # 退群后清掉入群时间，下次进群会重新记录
        self.state.drop_join_time(gid, uid)
        if should_notify:
            nickname = await get_nickname(event, uid)
            # 昵称取不到时 get_nickname 会回退成 QQ 号，此时不再重复拼一次 (QQ号)
            if nickname and nickname != uid:
                msg = f"{nickname}({uid}) 主动退群了"
            else:
                msg = f"{uid} 主动退群了"
            if did_block:
                msg += "，已拉黑"
            elif skipped_by_grace:
                msg += f"，进群已满{format_duration(grace_seconds)}，未拉黑"
            await event.send(event.plain_result(msg))

    async def _on_increase(self, event: AiocqhttpMessageEvent, gid: str, uid: str, client):
        # 记录入群时间，供退群拉黑宽限判定（跟随主群时按本群实际入群时间记录）
        self.state.record_join(gid, uid)
        # 有人进群（含站外直接审批）：对账清除其待审批登记，待审核计数不再占位
        self.state.drop_pending(lambda k, r: r.get("gid") == gid and r.get("uid") == uid)
        # 进群欢迎
        join_welcome = await self.db.get(gid, "join_welcome")
        if join_welcome:
            nickname = await get_nickname(event, uid)
            # 兼容 {nickname}/{qq} 双变量;用 replace 避免 format 缺键抛异常
            welcome = str(join_welcome).replace("{nickname}", nickname).replace("{qq}", uid)
            if welcome:
                try:
                    chain = parse_cq_to_chain(welcome, allowed_roots=[self.cfg.data_dir, self.cfg.plugin_dir])
                except Exception as e:
                    logger.warning(f"解析进群欢迎词失败: {e}, 回退为纯文本")
                    chain = []
                if chain:
                    try:
                        # 优先用 chain_result (当前主干通用写法)
                        await event.send(event.chain_result(chain))
                    except Exception as e:
                        logger.warning(f"发送欢迎词富文本失败: {e}, 回退为纯文本")
                        await event.send(event.plain_result(welcome))
                else:
                    await event.send(event.plain_result(welcome))
        # 进群禁言
        join_ban_time = await self.db.get(gid, "join_ban_time", 0)
        if join_ban_time > 0:
            try:
                await client.set_group_ban(
                    group_id=int(gid),
                    user_id=int(uid),
                    duration=join_ban_time,
                )
            except Exception:
                pass
