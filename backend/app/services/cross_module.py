"""跨模块查询与校验辅助函数：航次编排业务链路中的交叉验证逻辑。

每个函数都基于真实数据流设计，用于各领域服务在登记和动作执行时
检查跨模块约束。
"""
from __future__ import annotations

from typing import Any, Callable

from app.store import store


def require_entity(module: str, entity_id: str | int, label: str = "") -> dict[str, Any] | None:
    """按编号查找目标模块记录，未找到返回 None。"""
    try:
        entry_id = int(entity_id) if isinstance(entity_id, str) and entity_id.isdigit() else int(entity_id)
    except (ValueError, TypeError):
        return None
    return store.find(module, entry_id)


def entity_matches_status(
    module: str,
    entity_id: str | int,
    expected_statuses: list[str],
) -> tuple[bool, str]:
    """校验目标记录是否存在且状态在预期集合内。"""
    entry = require_entity(module, entity_id)
    if entry is None:
        return False, f"{module} 记录 {entity_id} 不存在"
    current_status = entry.get("status", "")
    if current_status not in expected_statuses:
        return False, f"{module} 记录 {entity_id} 状态为「{current_status}」，要求是 {expected_statuses}"
    return True, ""


def vessel_confirmed(vessel_id: str | int) -> tuple[bool, str]:
    """船舶必须已确认才能用于创建航次。"""
    return entity_matches_status("vessel", vessel_id, ["已确认"])


def route_confirmed(route_id: str | int) -> tuple[bool, str]:
    """航线必须已确认才能用于创建航次。"""
    return entity_matches_status("route", route_id, ["已确认"])


def vessel_not_sealed(vessel_id: str | int) -> tuple[bool, str]:
    """船舶未被封存才能创建航次。"""
    entry = require_entity("vessel", vessel_id)
    if entry is None:
        return False, f"船舶 {vessel_id} 不存在"
    if entry.get("status") == "已封存":
        return False, f"船舶 {vessel_id} 已被封存，不能创建新航次"
    return True, ""


def voyage_not_completed(voyage_id: str | int) -> tuple[bool, str]:
    """航次未完成才能关联新货物或船员排班。"""
    entry = require_entity("voyage", voyage_id)
    if entry is None:
        return False, f"航次 {voyage_id} 不存在"
    if entry.get("status") == "已完成":
        return False, f"航次 {voyage_id} 已完成，不允许新增关联记录"
    return True, ""


def voyage_exists(voyage_id: str | int) -> tuple[bool, str]:
    """航次存在性检查。"""
    entry = require_entity("voyage", voyage_id)
    if entry is None:
        return False, f"航次 {voyage_id} 不存在"
    return True, ""


def check_cargo_tonnage(voyage_id: str | int, cargo_tonnage: float) -> tuple[bool, str]:
    """货物登记时校验航次上全部货物总吨位不超船舶载重吨。"""
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return False, f"航次 {voyage_id} 不存在"

    vessel_id = voyage.get("船舶编号", "")
    vessel = require_entity("vessel", vessel_id)
    if vessel is None:
        return False, f"船舶 {vessel_id} 不存在"

    dwt_str = str(vessel.get("载重吨", "0"))
    try:
        dwt = float(dwt_str) if dwt_str.replace(".", "").isdigit() else 0
    except (ValueError, TypeError):
        dwt = 0

    # 计算现有货物总吨位
    existing_tonnage = 0.0
    for cargo_row in store.rows("cargo"):
        if str(cargo_row.get("装载航次", "")) == str(voyage_id) and cargo_row.get("status") != "已卸货":
            try:
                existing_tonnage += float(str(cargo_row.get("总吨数", 0)))
            except (ValueError, TypeError):
                pass

    if existing_tonnage + cargo_tonnage > dwt:
        return False, f"货物总吨位 {existing_tonnage + cargo_tonnage} 超过船舶载重吨 {dwt}"
    return True, ""


def check_crew_shift_overlap(
    crew_name: str,
    embark_date: str,
    disembark_date: str,
    exclude_voyage_id: str | int | None = None,
) -> tuple[bool, str]:
    """同一船员不能同时在两个重叠航次中排班。"""
    from datetime import date as date_type

    try:
        new_start = date_type.fromisoformat(embark_date)
        new_end = date_type.fromisoformat(disembark_date)
    except (ValueError, TypeError):
        # 日期格式无法解析时不拦截（让基础校验处理）
        return True, ""

    for shift_row in store.rows("crew_shift"):
        if str(shift_row.get("船员姓名", "")) != crew_name:
            continue
        if shift_row.get("status") == "已下船":
            continue
        if exclude_voyage_id is not None and str(shift_row.get("id")) == str(exclude_voyage_id):
            continue

        exist_embark = str(shift_row.get("上船日期", ""))
        exist_disembark = str(shift_row.get("下船日期", ""))
        try:
            exist_start = date_type.fromisoformat(exist_embark)
            exist_end = date_type.fromisoformat(exist_disembark)
        except (ValueError, TypeError):
            continue

        # 日期重叠检测
        if new_start <= exist_end and new_end >= exist_start:
            return False, f"船员 {crew_name} 在 {embark_date} 至 {disembark_date} 与已有排班（{exist_embark} 至 {exist_disembark}）重叠"
    return True, ""


def port_call_in_sequence(voyage_id: str | int) -> tuple[bool, str]:
    """港口挂靠必须按航线顺序：前一个挂靠未离港不能新增后续挂靠。"""
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return True, ""  # 存在性由基础逻辑校验

    port_calls = [
        row for row in store.rows("port_call")
        if str(row.get("航次编号", "")) == str(voyage_id)
    ]
    # 按 id 模拟顺序
    port_calls.sort(key=lambda r: int(r.get("id", 0)))

    for i in range(len(port_calls) - 1):
        prev = port_calls[i]
        if prev.get("status") != "已离港":
            return False, f"前一个挂靠（{prev.get('挂靠港口', '')}）尚未离港，不能新增后续挂靠"
    return True, ""


def check_fuel_consumption_between_refuels(
    voyage_id: str | int,
    previous_fuel_qty: float,
) -> tuple[bool, str]:
    """同航次上一次加油后消耗未核验，不能新增燃料记录。"""
    fuel_logs = [
        row for row in store.rows("fuel_log")
        if str(row.get("船舶编号", "")) == str(voyage_id) or True
    ]
    # 查找最近一次待核验或草稿状态的燃料记录
    for log in fuel_logs:
        if log.get("status") in ("草稿", "待核验"):
            return False, "同航次存在未核验的燃料记录，请先完成核验"
    return True, ""


def weather_affects_voyage(sea_area: str) -> list[dict[str, Any]]:
    """气象预警影响特定海域后，返回经过该海域的未完成航次列表。"""
    affected_voyages: list[dict[str, Any]] = []
    for voyage_row in store.rows("voyage"):
        if voyage_row.get("status") == "已完成":
            continue
        # 通过航线查海域
        route_id = voyage_row.get("航线编号", "")
        route = require_entity("route", route_id)
        if route is None:
            continue
        # 检查航线经停港口是否涉及预警海域
        via_ports = str(route.get("经停港口", ""))
        if sea_area in via_ports:
            affected_voyages.append(voyage_row)
    return affected_voyages


def port_call_arrived(port_call_id: str | int) -> tuple[bool, str]:
    """港口挂靠已到达才能发起通关申报。"""
    return entity_matches_status("port_call", port_call_id, ["已确认"])


def _parse_day(value: Any):
    """宽松解析日期（YYYY-MM-DD），失败返回 None。"""
    from datetime import date as date_type

    try:
        return date_type.fromisoformat(str(value).strip()[:10])
    except (ValueError, TypeError):
        return None


def same_port_call_index(voyage_id: str | int, port_name: str) -> int:
    """返回指定航次在该港口的挂靠次数（即最新一次同港停靠的站次序号，1 起）。

    同港二次经停时，仅按航次+港口无法区分是哪一次停靠，
    因此靠港申报凭证必须显式登记站次，由本函数核对实际挂靠顺序；
    该港口没有挂靠记录时返回 0。
    """
    calls = [
        row for row in store.rows("port_call")
        if str(row.get("航次编号", "")) == str(voyage_id)
        and str(row.get("挂靠港口", "")).strip() == str(port_name).strip()
    ]
    return len(calls)


def find_port_call(voyage_id: str | int, port_name: str, call_index: int) -> dict[str, Any] | None:
    """按航次、港口、同港站次定位具体一次挂靠记录。"""
    calls = [
        row for row in store.rows("port_call")
        if str(row.get("航次编号", "")) == str(voyage_id)
        and str(row.get("挂靠港口", "")).strip() == str(port_name).strip()
    ]
    calls.sort(key=lambda r: int(r.get("id", 0)))
    if call_index < 1 or call_index > len(calls):
        return None
    return calls[call_index - 1]


def call_permit_validity_check(
    voyage_id: str | int,
    port_name: str,
    call_index: int,
    valid_from: Any,
    valid_to: Any,
) -> tuple[bool, str]:
    """靠港申报凭证校验：航次/挂靠站次真实存在，且授权区间覆盖该站实际到港。

    - 按航线修订后的挂靠顺序核对站次，解决同港二次经停无法判定本次停靠的问题；
    - 有效期区间必须包含该站实际到港（缺失实际到港时回退用预计到港）；
    - 晚到更正导致实际到港落在区间外时拦截，提示等待航线更新或补足到港证据。
    """
    if not voyage_id:
        return False, "航次编号不能为空"
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return False, f"航次 {voyage_id} 不存在"

    try:
        index = int(call_index)
    except (ValueError, TypeError):
        return False, f"挂靠站次「{call_index}」不是有效序号"
    if index < 1:
        return False, "挂靠站次必须从 1 开始"

    call = find_port_call(voyage_id, port_name, index)
    if call is None:
        total = sum(
            1 for row in store.rows("port_call")
            if str(row.get("航次编号", "")) == str(voyage_id)
            and str(row.get("挂靠港口", "")).strip() == str(port_name).strip()
        )
        return False, (
            f"航次 {voyage_id} 在 {port_name} 只有 {total} 次挂靠，"
            f"不能登记第 {index} 站靠港申报凭证"
        )

    start = _parse_day(valid_from)
    end = _parse_day(valid_to)
    if start is None or end is None:
        return False, "凭证有效期起止日期格式应为 YYYY-MM-DD"
    if start > end:
        return False, f"凭证有效期起 {valid_from} 晚于止 {valid_to}，授权区间无效"

    arrival_raw = call.get("实际到港") or call.get("预计到港")
    arrival = _parse_day(arrival_raw)
    if arrival is None:
        return False, f"挂靠记录 {call.get('id')} 缺少可核对的到港时间"
    if not (start <= arrival <= end):
        return False, (
            f"第 {index} 站实际到港 {arrival_raw} 不在授权区间 "
            f"{valid_from} 至 {valid_to} 内（晚到更正冲突），"
            "需等待航线更新或补足到港证据后再提交"
        )
    return True, ""


def resolve_call_permit(permit_ref: str | int) -> dict[str, Any] | None:
    """按数字 id 或可读凭证编号（PERM-xxxx）定位靠港申报凭证。"""
    permit = require_entity("call_permit", permit_ref)
    if permit is not None:
        return permit
    ref = str(permit_ref).strip()
    for row in store.rows("call_permit"):
        if str(row.get("凭证编号", "")).strip() == ref:
            return row
    return None


def permit_already_consumed(permit_id: str | int, exclude_clearance_id: str | int | None = None) -> bool:
    """一份审核通过的靠港申报凭证不能用于两次经停：已被审核通过的申报占用即视为已用。

    申报中登记的可能是数字 id 或可读凭证编号，统一解析回凭证记录后再比对。
    """
    target = resolve_call_permit(permit_id)
    target_id = int(target["id"]) if target is not None else str(permit_id).strip()
    for clearance in store.rows("clearance"):
        ref = str(clearance.get("靠港凭证编号", "")).strip()
        if not ref:
            continue
        if exclude_clearance_id is not None and str(clearance.get("id")) == str(exclude_clearance_id):
            continue
        if clearance.get("status") != "审核通过":
            continue
        referenced = resolve_call_permit(ref)
        referenced_id = int(referenced["id"]) if referenced is not None else ref
        if referenced_id == target_id:
            return True
    return False


def permit_bind_match(permit: dict[str, Any], clearance: dict[str, Any]) -> tuple[bool, str]:
    """核对凭证授权的航次/港口/站次与申报、实际挂靠三者一致。"""
    voyage_id = clearance.get("航次编号", "")
    port_name = clearance.get("申报港口", "")
    if str(permit.get("航次编号", "")) != str(voyage_id):
        return False, f"凭证航次 {permit.get('航次编号')} 与申报航次 {voyage_id} 不一致"
    if str(permit.get("申报港口", "")).strip() != str(port_name).strip():
        return False, f"凭证授权港口 {permit.get('申报港口')} 与申报港口 {port_name} 不一致"

    call = find_port_call(voyage_id, port_name, int(permit.get("挂靠站次", 0) or 0))
    if call is None:
        return False, "凭证登记的挂靠站次在当前航线中不存在，需等待航线更新"
    if str(call.get("挂靠港口", "")).strip() != str(port_name).strip():
        return False, "凭证站次对应的实际挂靠港口与申报港口不符"

    ok, msg = call_permit_validity_check(
        voyage_id,
        port_name,
        int(permit.get("挂靠站次", 0) or 0),
        permit.get("有效期起"),
        permit.get("有效期止"),
    )
    if not ok:
        return False, msg
    return True, ""


def clearance_permit_review(clearance_id: str | int) -> tuple[bool, str]:
    """通关申报审核流水线：关联靠港申报凭证，再校验实际停靠与可办理授权区间。

    规则：
    1. 申报必须关联一份靠港申报凭证；未关联的同港申报退回代理补证；
    2. 凭证须已审核通过且在有效期区间内覆盖该站实际到港；
    3. 一份审核凭证只能办理一次经停，已被其他审核通过申报占用即拒绝。
    """
    clearance = require_entity("clearance", clearance_id)
    if clearance is None:
        return False, f"通关申报 {clearance_id} 不存在"

    permit_id = clearance.get("靠港凭证编号", "")
    if not str(permit_id).strip():
        return False, "申报未关联靠港申报凭证，无法判定本次停靠站次，请由代理补证后再交"

    permit = resolve_call_permit(permit_id)
    if permit is None:
        return False, f"靠港申报凭证 {permit_id} 不存在，请补证后重新提交"
    if permit.get("status") != "审核通过":
        return False, (
            f"靠港申报凭证 {permit_id} 当前状态为「{permit.get('status')}」，"
            "须审核通过后才能办理通关"
        )

    ok, msg = permit_bind_match(permit, clearance)
    if not ok:
        return False, msg

    if permit_already_consumed(permit["id"], exclude_clearance_id=clearance_id):
        return False, (
            f"靠港申报凭证 {permit.get('凭证编号') or permit_id} 已用于另一次同港经停的申报，"
            "一份审核凭证不能用于两次经停，请提交新的靠港申报凭证"
        )
    return True, ""


def clearance_approved_required(voyage_id: str | int) -> tuple[bool, str]:
    """航次有通关申报且审核通过才能允许装卸。"""
    for clearance_row in store.rows("clearance"):
        if str(clearance_row.get("航次编号", "")) == str(voyage_id):
            if clearance_row.get("status") != "审核通过":
                return False, f"航次 {voyage_id} 通关申报未审核通过"
    return True, ""


def all_cargo_loaded_for_voyage(voyage_id: str | int) -> tuple[bool, list[dict[str, Any]]]:
    """获取航次上全部已装载货物，用于编制舱单。"""
    loaded_cargo: list[dict[str, Any]] = []
    for cargo_row in store.rows("cargo"):
        if str(cargo_row.get("装载航次", "")) == str(voyage_id) and cargo_row.get("status") == "已装载":
            loaded_cargo.append(cargo_row)
    if not loaded_cargo:
        return False, []
    return True, loaded_cargo


def charter_active_for_vessel(vessel_name: str) -> tuple[bool, str]:
    """租船合约已签认且未终止才能创建新航次。"""
    for charter_row in store.rows("charter"):
        if str(charter_row.get("租用船舶", "")) == vessel_name:
            if charter_row.get("status") == "已终止":
                return False, f"船舶 {vessel_name} 的租船合约已终止，不能创建新航次"
            if charter_row.get("status") == "已签认":
                return True, ""
    # 没有找到租船合约时允许（自营船舶）
    return True, ""


def crew_cert_valid_for_shift(crew_name: str) -> tuple[bool, str]:
    """船员证书过期或即将到期时不能排入新航次。"""
    from datetime import date as date_type

    today = date_type.today()
    for cert_row in store.rows("crew_cert"):
        if str(cert_row.get("船员姓名", "")) == crew_name:
            expiry_str = str(cert_row.get("有效期至", ""))
            try:
                expiry = date_type.fromisoformat(expiry_str)
            except (ValueError, TypeError):
                continue
            if expiry <= today:
                return False, f"船员 {crew_name} 的证书已到期（{expiry_str}），不能排入新航次"
            # 证书状态为已到期也拦截
            if cert_row.get("status") == "已到期":
                return False, f"船员 {crew_name} 的证书已标记到期，不能排入新航次"
    return True, ""


def seal_vessel_cascade(vessel_id: str | int) -> tuple[bool, str]:
    """船舶封存后级联检查所有进行中航次。"""
    for voyage_row in store.rows("voyage"):
        if str(voyage_row.get("船舶编号", "")) == str(vessel_id):
            if voyage_row.get("status") not in ("已完成",):
                return False, f"船舶 {vessel_id} 存在未完成航次 {voyage_row.get('id', '')}，不能封存"
    return True, ""


def duplicate_manifest_check(voyage_id: str | int) -> tuple[bool, str]:
    """重复签认同一舱单不重复更新（幂等）。"""
    for manifest_row in store.rows("manifest"):
        if str(manifest_row.get("航次编号", "")) == str(voyage_id):
            if manifest_row.get("status") == "已签发":
                return False, f"航次 {voyage_id} 舱单已签发，不能重复签认"
    return True, ""


def voyage_complete_triggers_manifest(voyage_id: str | int) -> bool:
    """航次标记完成后自动检查是否需要生成舱单。"""
    ok, loaded = all_cargo_loaded_for_voyage(voyage_id)
    return ok


def concurrent_voyage_modification_check(
    voyage_id: str | int,
    expected_status: str,
) -> tuple[bool, str]:
    """并发修改航次的冲突检测：校验当前状态与预期是否一致。"""
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return False, f"航次 {voyage_id} 不存在"
    if voyage.get("status") != expected_status:
        return False, f"航次 {voyage_id} 状态已变更为「{voyage.get('status')}」，预期「{expected_status}」"
    return True, ""


# 10条业务链路的完整校验流水线
CROSS_CHAINS = {
    "vessel_route_to_voyage": {
        "description": "船舶已确认+航线已确认→创建航次",
        "checks": [vessel_confirmed, route_confirmed],
    },
    "voyage_to_cargo": {
        "description": "货物登记→关联未完成航次→总吨位不超载重吨",
        "checks": [voyage_not_completed],
        "tonnage_check": check_cargo_tonnage,
    },
    "voyage_to_crew_shift": {
        "description": "船员排班→指定航次→同一船员不跨重叠航次",
        "checks": [voyage_not_completed],
        "crew_overlap_check": check_crew_shift_overlap,
        "crew_cert_check": crew_cert_valid_for_shift,
    },
    "voyage_to_port_call": {
        "description": "港口挂靠→按航线顺序→前一个挂靠未离港不能新增后续",
        "checks": [voyage_exists],
        "sequence_check": port_call_in_sequence,
    },
    "voyage_to_fuel_log": {
        "description": "燃料记录→关联航次→同航次两次加油消耗核验",
        "consumption_check": check_fuel_consumption_between_refuels,
    },
    "weather_to_voyage": {
        "description": "气象预警→影响海域→自动标记未完成航次",
        "affected_voyages": weather_affects_voyage,
    },
    "port_call_to_clearance": {
        "description": "港口挂靠到达→靠港申报凭证按站次授权→港口代理发起通关申报→审核通过后允许装卸",
        "checks": [port_call_arrived],
        "permit_review": clearance_permit_review,
    },
    "call_permit_to_clearance": {
        "description": "靠港申报凭证→按航线修订核对同港站次→有效期覆盖实际到港→一凭证只办一次经停",
        "validity_check": call_permit_validity_check,
        "consume_check": permit_already_consumed,
        "review_check": clearance_permit_review,
    },
    "cargo_to_manifest": {
        "description": "全部货物装载→编制舱单→汇总件数和吨位",
        "loaded_check": all_cargo_loaded_for_voyage,
        "duplicate_check": duplicate_manifest_check,
    },
    "charter_to_voyage": {
        "description": "租船合约签认→船舶可创建新航次→合约到期后禁止",
        "checks": [charter_active_for_vessel],
    },
    "crew_cert_to_shift": {
        "description": "船员证书到期/过期→该船员不能排入新航次",
        "checks": [crew_cert_valid_for_shift],
    },
}