"""名单合并与优先级规则（全仓唯一实现）。

规则：
- 全局名单开关开启：先识别全局名单，再识别本群名单（白名单 allow_ids / 黑名单 block_ids），
  计算命中集合时取并集；关闭：只看本群名单。
- 同一账号不能在全局名单和任何群名单中重复存在：
  * 加入全局名单时，自动从所有显式群名单与默认模板移除；
  * 往本群名单添加时若已在全局名单，返回 global_exists，由调用方提示“无需重复添加”；
  * 面板保存群名单时，全局名单里已有的账号只留在全局名单，并移除本群副本。
- 跟随主群配置生效时，群名单归属主群：读取与写入都指向主群；写入后同步跟随群快照。
- 自动拉黑（退群拉黑、进群审核/黑词拉黑、拉黑指令不填名单名）只写入本群黑名单
  （跟随主群时为主群黑名单），不写全局黑名单，与「全局黑名单」开关无关；
  只有拉黑指令明确填写“全局”或在面板「全局配置」维护时才写入全局黑名单。
"""

from __future__ import annotations

from astrbot.api import logger

KIND_ALLOW = "allow"
KIND_BLOCK = "block"
FIELD_BY_KIND = {KIND_ALLOW: "allow_ids", KIND_BLOCK: "block_ids"}
LABEL_BY_KIND = {KIND_ALLOW: "白名单", KIND_BLOCK: "黑名单"}

STATUS_ADDED = "added"
STATUS_EXISTS = "exists"
STATUS_GLOBAL_EXISTS = "global_exists"
STATUS_INVALID = "invalid"
STATUS_UNSUPPORTED_LIST = "unsupported_list"

GLOBAL_SCOPE_NAME = "全局"


def merge_ids(*groups) -> list[str]:
    """按传入顺序合并多个名单并去重（靠前的名单优先级更高）。"""
    result: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for item in group or []:
            uid = str(item).strip()
            if uid and uid not in seen:
                seen.add(uid)
                result.append(uid)
    return result


class QQAdminListOps:
    def __init__(self, cfg, db, global_list):
        self.cfg = cfg
        self.db = db
        self.global_list = global_list

    # ============================== 归属与解析 ==============================

    @staticmethod
    def clean_uid(uid) -> str:
        return str(uid or "").strip()

    def owner_of(self, gid: str) -> str:
        """返回名单归属群：生效中的跟随主群返回主群 id，否则返回本群 id。"""
        gid = str(gid)
        master = self.db.follow_master_of(gid)
        if not master:
            return gid
        locks = self.db.single_group_state().get("locks", {})
        return master if locks.get(gid) == master else gid

    async def resolve_allow(self, gid: str) -> list[str]:
        owner = self.owner_of(gid)
        allow_group = [str(x) for x in await self.db.get(owner, "allow_ids", [])]
        use_global = bool(await self.db.get(owner, "use_global_allow", False))
        if use_global:
            return merge_ids(self.global_list.get(KIND_ALLOW), allow_group)
        return merge_ids(allow_group)

    async def resolve_block(self, gid: str) -> list[str]:
        owner = self.owner_of(gid)
        block_group = [str(x) for x in await self.db.get(owner, "block_ids", [])]
        use_global = bool(await self.db.get(owner, "use_global_block", False))
        if use_global:
            return merge_ids(self.global_list.get(KIND_BLOCK), block_group)
        return merge_ids(block_group)

    def in_global(self, kind: str, uid: str) -> bool:
        if kind not in FIELD_BY_KIND:
            raise ValueError("kind must be 'allow' or 'block'")
        return self.clean_uid(uid) in self.global_list.get(kind)

    def global_items(self, kind: str) -> list[str]:
        if kind not in FIELD_BY_KIND:
            raise ValueError("kind must be 'allow' or 'block'")
        return self.global_list.get(kind)

    async def use_global(self, gid: str, kind: str) -> bool:
        owner = self.owner_of(gid)
        field = "use_global_allow" if kind == KIND_ALLOW else "use_global_block"
        return bool(await self.db.get(owner, field, False))

    # ============================== 写入：全局名单 ==============================

    async def add_to_global(self, kind: str, uid: str) -> str:
        if kind not in FIELD_BY_KIND:
            raise ValueError("kind must be 'allow' or 'block'")
        clean = self.clean_uid(uid)
        if not clean.isdigit():
            return STATUS_INVALID
        was_in_global = clean in self.global_list.get(kind)
        if not was_in_global:
            self.global_list.add(kind, clean)
        # 即使原本已在全局名单，也顺手清理一次群名单里的历史重复项
        await self._strip_from_groups(kind, [clean])
        return STATUS_EXISTS if was_in_global else STATUS_ADDED

    async def set_global_list(self, kind: str, items: list[str]) -> list[str]:
        """覆写全局名单并合并：列表中的账号从所有群名单/默认模板移除。"""
        if not isinstance(items, list):
            raise ValueError("items must be a list")
        if kind not in FIELD_BY_KIND:
            raise ValueError("list_type must be 'allow' or 'block'")
        cleaned: list[str] = []
        for item in items:
            uid = str(item).strip()
            if uid.isdigit() and uid not in cleaned:
                cleaned.append(uid)
        self.global_list.set(kind, cleaned)
        await self._strip_from_groups(kind, cleaned)
        return cleaned

    # ============================== 写入：群名单 ==============================

    async def add_to_default_block(self, gid: str, uid: str) -> str:
        """向当前群（跟随主群则为主群）的默认黑名单添加；已在全局黑名单则拒绝。"""
        clean = self.clean_uid(uid)
        if not clean.isdigit():
            return STATUS_INVALID
        owner = self.owner_of(gid)
        if clean in self.global_list.get(KIND_BLOCK):
            return STATUS_GLOBAL_EXISTS
        current = [str(x) for x in await self.db.get(owner, "block_ids", [])]
        if clean in current:
            return STATUS_EXISTS
        await self.db.add(owner, "block_ids", clean)
        await self.db.sync_followers_of(owner)
        return STATUS_ADDED

    async def add_auto_block(self, gid: str, uid: str) -> dict:
        """自动拉黑（退群/审核/拉黑命令不填名单）：只写本群（跟随主群则归属主群）黑名单，不写全局黑名单。

        该规则与「全局黑名单」开关无关：即使开关开启，自动拉黑也只落到本群黑名单，
        不会影响其他群；目标已在全局黑名单时沿用去重规则返回 global_exists，不再写入群名单。
        """
        clean = self.clean_uid(uid)
        if not clean.isdigit():
            return {"status": STATUS_INVALID, "scope": "default", "name": ""}
        status = await self.add_to_default_block(gid, clean)
        return {"status": status, "scope": "default", "name": ""}

    async def add_to_block(self, gid: str, uid: str, list_name: str = "") -> dict:
        """拉黑命令统一入口：名单名留空只写本群黑名单（走自动规则，不写全局），填“全局”写全局黑名单，其余名称不支持。"""
        clean = self.clean_uid(uid)
        name_text = str(list_name or "").strip()
        if not clean.isdigit():
            return {"status": STATUS_INVALID, "scope": "default", "name": name_text}
        if not name_text:
            return await self.add_auto_block(gid, clean)
        if name_text == GLOBAL_SCOPE_NAME:
            status = await self.add_to_global(KIND_BLOCK, clean)
            return {"status": status, "scope": "global", "name": GLOBAL_SCOPE_NAME}
        return {"status": STATUS_UNSUPPORTED_LIST, "scope": "unsupported", "name": name_text}

    # ============================== 内部：合并清理 ==============================

    async def _strip_from_groups(self, kind: str, uids) -> list[str]:
        remove = {self.clean_uid(uid) for uid in uids if self.clean_uid(uid)}
        if not remove:
            return []
        field = FIELD_BY_KIND[kind]
        # 1) 默认群模板（跟随默认配置的群共用）
        await self._strip_default_template(field, remove)
        # 2) 各独立群/主群的显式记录（生效中的跟随群跳过，由主群同步覆盖）
        changed_owners: list[str] = []
        for gid in self.db.list_group_ids():
            if self.owner_of(gid) != gid:
                continue
            if await self.db.remove_values(gid, field, remove):
                changed_owners.append(gid)
        # 3) 主群名单变化后同步跟随群快照
        for owner in changed_owners:
            await self.db.sync_followers_of(owner)
        return changed_owners

    async def _strip_default_template(self, field: str, remove: set[str]) -> None:
        current = [str(uid) for uid in (self.db.default_cfg.get(field) or [])]
        kept = [uid for uid in current if uid not in remove]
        changed = len(kept) != len(current)
        if self.cfg is None:
            if changed:
                self.db.default_cfg[field] = kept
            return
        try:
            cfg_current = [str(uid) for uid in (self.cfg.default.get(field) or [])]
        except Exception:
            cfg_current = current
        cfg_kept = [uid for uid in cfg_current if uid not in remove]
        if len(cfg_kept) != len(cfg_current):
            self.cfg.default[field] = cfg_kept
            changed = True
        if not changed:
            return
        try:
            self.cfg.save_config()
        except Exception as e:
            logger.warning(f"保存默认群名单失败: {e}")
        try:
            self.db.default_cfg = self.cfg.build_group_default_config()
        except Exception:
            self.db.default_cfg[field] = kept
