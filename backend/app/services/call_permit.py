"""靠港申报凭证领域服务：按航线修订的挂靠站次和申报有效期核对授权区间。

用于解决同港二次经停时通关申报无法判定本次停靠的问题：
一份凭证对应航次在某一港口的确定站次，代理凭它办理对应一站的通关。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.cross_module import (
    call_permit_validity_check,
    find_port_call,
    permit_already_consumed,
    voyage_exists,
)


class CallPermitService(BaseModuleService):
    MODULE = "call_permit"
    ENTITY = "靠港申报凭证"
    OPERATION_TERM = "审核凭证"
    LIST_FIELDS = [
        "凭证编号",
        "航次编号",
        "申报港口",
        "挂靠站次",
        "挂靠记录编号",
        "有效期起",
        "有效期止",
        "代理人员",
        "备注说明",
    ]
    REQUIRED_FIELDS = ["航次编号", "申报港口", "挂靠站次", "有效期起", "有效期止"]
    STATUS_ORDER = ["草稿", "待审核", "审核通过", "已失效"]
    ACTION_RULES = {"审核凭证": "审核通过", "退回补证": "草稿", "标记失效": "已失效"}
    NEGATIVE_ACTIONS = ["标记失效"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        # 跨模块校验必须在创建条目之前执行，避免自身条目影响后续判断

        # 跨模块校验：航次必须存在
        voyage_id = values.get("航次编号", "")
        if voyage_id:
            ok, msg = voyage_exists(voyage_id)
            if not ok:
                return None, f"凭证登记失败：{msg}"

        # 跨模块校验：站次真实存在、授权区间覆盖该站实际到港（含晚到更正冲突识别）
        if voyage_id:
            ok, msg = call_permit_validity_check(
                voyage_id,
                values.get("申报港口", ""),
                values.get("挂靠站次", 0),
                values.get("有效期起", ""),
                values.get("有效期止", ""),
            )
            if not ok:
                return None, f"凭证登记失败：{msg}"

        # 基础必填校验和创建
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing

        # 回填凭证编号与挂靠记录编号，便于通关申报关联与实际站次回查
        if not entry.get("凭证编号"):
            entry["凭证编号"] = f"PERM-{entry['id']:04d}"
        if not entry.get("挂靠记录编号"):
            call = find_port_call(
                values.get("航次编号", ""),
                values.get("申报港口", ""),
                int(values.get("挂靠站次", 0) or 0),
            )
            if call is not None:
                entry["挂靠记录编号"] = call.get("id")
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        # 已用于审核通过申报的凭证不能失效，保证已办旧站仍可回查实际站次与原时间
        if action == "标记失效" and permit_already_consumed(entry_id):
            return None, "该凭证已用于通关申报，不能标记失效，已办记录仍需回查实际站次"

        return super().run_action(entry_id, action)
