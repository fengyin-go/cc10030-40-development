"""通关申报领域服务：跨模块业务链路（挂靠→靠港凭证→通关）校验。

同港二次经停时，申报本身无法判定本次停靠，必须关联按航线修订和有效期
核对的靠港申报凭证；审核时再校验实际停靠与可办理的授权区间，一份审核
凭证不能用于两次经停。无法归属的同港申报允许先登记，由代理补证后再提交审核。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.cross_module import (
    clearance_permit_review,
    voyage_exists,
)


class ClearanceService(BaseModuleService):
    MODULE = "clearance"
    ENTITY = "申报单"
    OPERATION_TERM = "审核申报"
    LIST_FIELDS = ["航次编号", "申报类型", "申报港口", "靠港凭证编号", "提交时间", "审批状态", "海关编号", "有效期", "备注说明"]
    REQUIRED_FIELDS = ["航次编号", "申报类型", "申报港口"]
    STATUS_ORDER = ["草稿", "待审核", "审核通过", "已失效"]
    ACTION_RULES = {"审核申报": "审核通过", "退回补充": "草稿", "标记失效": "已失效"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        # 跨模块校验：航次必须存在
        voyage_id = values.get("航次编号", "")
        if voyage_id:
            ok, msg = voyage_exists(voyage_id)
            if not ok:
                return None, f"申报登记失败：{msg}"

        # 同港二次经停无法只按航次+港口判定本次停靠，凭证缺失时允许先登记，
        # 但审核会被拦截并提示代理补证后再交。
        if not str(values.get("靠港凭证编号", "")).strip():
            values = {**values, "靠港凭证编号": ""}

        # 基础必填校验和创建
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 审核流水线：关联靠港申报凭证，再校验实际停靠与可办理的授权区间，
        # 一份审核凭证不能用于两次经停。
        if action == "审核申报":
            ok, msg = clearance_permit_review(entry_id)
            if not ok:
                # 退回代理补证/等待航线更新，申报保留原状态可再次提交
                return None, f"审核申报失败：{msg}"

        return super().run_action(entry_id, action)
