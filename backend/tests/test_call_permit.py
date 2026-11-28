"""靠港申报凭证与同港二次经停通关链路测试。

覆盖场景（东港两次经停、晚到更正冲突）：
1. 凭证按航线修订后的同港站次登记，授权区间必须覆盖实际到港；
2. 站次不存在、有效期不覆盖晚到时间的凭证被拦截；
3. 通关申报关联凭证后才能审核通过；
4. 一份审核凭证不能用于两次经停，第二站须用新凭证；
5. 已办旧站凭证不可失效，无凭证申报可补证后再交。
"""
from __future__ import annotations

import pytest

from app.services.call_permit import CallPermitService
from app.services.clearance import ClearanceService
from app.services.port_call import PortCallService
from app.services.vessel import VesselService
from app.services.voyage import VoyageService
from app.services.cross_module import (
    call_permit_validity_check,
    clearance_permit_review,
    find_port_call,
    permit_already_consumed,
    same_port_call_index,
)


def _vessel_and_voyage(name: str):
    vessel_svc = VesselService()
    vessel, _ = vessel_svc.create_entry({
        "船名": name, "总吨位": "30000", "载重吨": "50000",
    })
    assert vessel is not None
    vessel_svc.run_action(vessel["id"], "确认档案")

    voyage_svc = VoyageService()
    voyage, _ = voyage_svc.create_entry({
        "船舶编号": vessel["id"], "航线编号": 3, "计划离港": "2026-12-01",
    })
    assert voyage is not None
    return vessel["id"], voyage["id"]


def _two_donggang_calls(voyage_id: int):
    """在同一航次登记东港两次经停，并完成第一次靠泊与离港。"""
    svc = PortCallService()
    first, _ = svc.create_entry({
        "航次编号": voyage_id,
        "挂靠港口": "东港",
        "预计到港": "2026-11-10",
        "实际到港": "2026-11-10",
        "代理人员": "甲代理",
    })
    assert first is not None
    svc.run_action(first["id"], "确认挂靠")
    svc.run_action(first["id"], "申报离港")

    # 晚到更正：第二站实际到港晚于预计
    second, _ = svc.create_entry({
        "航次编号": voyage_id,
        "挂靠港口": "东港",
        "预计到港": "2026-11-18",
        "实际到港": "2026-11-22",
        "代理人员": "乙代理",
    })
    assert second is not None
    return first["id"], second["id"]


@pytest.fixture()
def donggang_scenario():
    _, voyage_id = _vessel_and_voyage("东港二次经停测试船")
    first_call, second_call = _two_donggang_calls(voyage_id)
    return voyage_id, first_call, second_call


class TestSamePortCallIndex:
    def test_index_distinguishes_two_calls(self, donggang_scenario):
        voyage_id, first_call, second_call = donggang_scenario
        assert same_port_call_index(voyage_id, "东港") == 2
        assert find_port_call(voyage_id, "东港", 1)["id"] == first_call
        assert find_port_call(voyage_id, "东港", 2)["id"] == second_call

    def test_unknown_port_returns_zero(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        assert same_port_call_index(voyage_id, "不存在港") == 0
        assert find_port_call(voyage_id, "东港", 3) is None


class TestCallPermitValidity:
    def test_permit_covering_arrival_passes(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        ok, msg = call_permit_validity_check(
            voyage_id, "东港", 1, "2026-11-05", "2026-11-15")
        assert ok, msg

    def test_permit_for_missing_call_index_blocked(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        ok, msg = call_permit_validity_check(
            voyage_id, "东港", 3, "2026-11-05", "2026-11-30")
        assert not ok
        assert "只有 2 次挂靠" in msg

    def test_late_arrival_outside_window_blocked(self, donggang_scenario):
        """晚到更正：第二站实际到港 11-22，旧有效期止于 11-20，必须拦截。"""
        voyage_id, _, _ = donggang_scenario
        ok, msg = call_permit_validity_check(
            voyage_id, "东港", 2, "2026-11-12", "2026-11-20")
        assert not ok
        assert "晚到更正" in msg

    def test_inverted_window_blocked(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        ok, msg = call_permit_validity_check(
            voyage_id, "东港", 1, "2026-11-20", "2026-11-01")
        assert not ok
        assert "授权区间无效" in msg

    def test_delayed_second_stop_into_overlap_passes(self, donggang_scenario):
        """第二站推迟到两段有效期相交后，新凭证覆盖实际到港即可办理。"""
        voyage_id, _, _ = donggang_scenario
        ok, msg = call_permit_validity_check(
            voyage_id, "东港", 2, "2026-11-18", "2026-11-25")
        assert ok, msg


class TestPermitService:
    def test_create_permit_autofills_code_and_call(self, donggang_scenario):
        voyage_id, first_call, _ = donggang_scenario
        svc = CallPermitService()
        permit, result = svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 1,
            "有效期起": "2026-11-05",
            "有效期止": "2026-11-15",
            "代理人员": "甲代理",
        })
        assert permit is not None, f"首次凭据应登记成功: {result}"
        assert str(permit["凭证编号"]).startswith("PERM-")
        assert permit["status"] == "草稿"

    def test_create_permit_with_conflicting_window_blocked(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        svc = CallPermitService()
        permit, msg = svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 2,
            "有效期起": "2026-11-12",
            "有效期止": "2026-11-20",
            "代理人员": "乙代理",
        })
        assert permit is None
        assert "晚到更正" in str(msg)

    def test_consumed_permit_cannot_expire(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        permit_svc = CallPermitService()
        permit, _ = permit_svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 1,
            "有效期起": "2026-11-05",
            "有效期止": "2026-11-15",
        })
        permit_svc.run_action(permit["id"], "审核凭证")

        clearance_svc = ClearanceService()
        clearance, _ = clearance_svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": permit["id"],
        })
        result, _ = clearance_svc.run_action(clearance["id"], "审核申报")
        assert result is not None
        assert permit_already_consumed(permit["id"])

        expired, msg = permit_svc.run_action(permit["id"], "标记失效")
        assert expired is None
        assert "不能标记失效" in msg


class TestClearanceReview:
    def test_review_without_permit_blocked(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        svc = ClearanceService()
        clearance, _ = svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
        })
        assert clearance is not None  # 允许先登记，补证后再交
        result, msg = svc.run_action(clearance["id"], "审核申报")
        assert result is None
        assert "补证" in msg

    def test_review_with_unapproved_permit_blocked(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        permit_svc = CallPermitService()
        permit, _ = permit_svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 1,
            "有效期起": "2026-11-05",
            "有效期止": "2026-11-15",
        })
        svc = ClearanceService()
        clearance, _ = svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": permit["id"],
        })
        result, msg = svc.run_action(clearance["id"], "审核申报")
        assert result is None
        assert "审核通过" in msg

    def test_one_permit_cannot_serve_two_calls(self, donggang_scenario):
        """旧的首次凭据已办第一站，第二站代理同时提交审核也不能复用它。"""
        voyage_id, _, _ = donggang_scenario
        permit_svc = CallPermitService()
        first_permit, _ = permit_svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 1,
            "有效期起": "2026-11-05",
            "有效期止": "2026-11-15",
        })
        permit_svc.run_action(first_permit["id"], "审核凭证")

        clearance_svc = ClearanceService()
        first_clearance, _ = clearance_svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": first_permit["id"],
        })
        result, msg = clearance_svc.run_action(first_clearance["id"], "审核申报")
        assert result is not None, msg

        # 第二站代理拿同一份旧凭证提交审核 → 拒绝
        second_clearance, _ = clearance_svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": first_permit["id"],
        })
        result, msg = clearance_svc.run_action(second_clearance["id"], "审核申报")
        assert result is None
        assert "不能用于两次经停" in msg

    def test_second_stop_uses_new_permit_after_reschedule(self, donggang_scenario):
        """第二站推迟至两段有效期相交：旧凭据办第一站，新申报凭证办第二站。"""
        voyage_id, _, _ = donggang_scenario
        permit_svc = CallPermitService()
        first_permit, _ = permit_svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 1,
            "有效期起": "2026-11-05",
            "有效期止": "2026-11-15",
        })
        permit_svc.run_action(first_permit["id"], "审核凭证")

        # 第二站新凭证：有效期覆盖晚到后的实际到港 11-22
        second_permit, msg = permit_svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 2,
            "有效期起": "2026-11-18",
            "有效期止": "2026-11-25",
            "代理人员": "乙代理",
        })
        assert second_permit is not None, msg
        permit_svc.run_action(second_permit["id"], "审核凭证")

        clearance_svc = ClearanceService()
        first_clearance, _ = clearance_svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": first_permit["id"],
        })
        ok1, m1 = clearance_svc.run_action(first_clearance["id"], "审核申报")
        assert ok1 is not None, m1

        # 第二站代理习惯填可读凭证编号而非数字 id
        second_clearance, _ = clearance_svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": second_permit["凭证编号"],
        })
        ok2, m2 = clearance_svc.run_action(second_clearance["id"], "审核申报")
        assert ok2 is not None, f"第二站凭新凭证应审核通过: {m2}"

        # 已办旧站仍可回查实际站次与原时间
        historical = find_port_call(voyage_id, "东港", 1)
        assert historical["实际到港"] == "2026-11-10"

    def test_consumption_detected_across_id_and_code_refs(self, donggang_scenario):
        """一单填数字 id、一单填凭证编号，占用判断也必须命中同一凭证。"""
        voyage_id, _, _ = donggang_scenario
        permit_svc = CallPermitService()
        permit, _ = permit_svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 1,
            "有效期起": "2026-11-05",
            "有效期止": "2026-11-15",
        })
        permit_svc.run_action(permit["id"], "审核凭证")

        clearance_svc = ClearanceService()
        first, _ = clearance_svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": permit["id"],
        })
        assert clearance_svc.run_action(first["id"], "审核申报")[0] is not None

        second, _ = clearance_svc.create_entry({
            "航次编号": voyage_id,
            "申报类型": "进出口",
            "申报港口": "东港",
            "靠港凭证编号": permit["凭证编号"],
        })
        result, msg = clearance_svc.run_action(second["id"], "审核申报")
        assert result is None
        assert "不能用于两次经停" in msg

    def test_permit_port_mismatch_blocked(self, donggang_scenario):
        voyage_id, _, _ = donggang_scenario
        permit_svc = CallPermitService()
        permit, _ = permit_svc.create_entry({
            "航次编号": voyage_id,
            "申报港口": "东港",
            "挂靠站次": 1,
            "有效期起": "2026-11-05",
            "有效期止": "2026-11-15",
        })
        permit_svc.run_action(permit["id"], "审核凭证")
        # 代理误把凭证挂到别的港口
        permit["申报港口"] = "西港"

        clearance_id = _pending_clearance(voyage_id, permit["id"])
        ok, msg = clearance_permit_review(clearance_id)
        assert not ok
        assert "申报港口" in msg


def _pending_clearance(voyage_id: int, permit_id: int) -> int:
    svc = ClearanceService()
    clearance, _ = svc.create_entry({
        "航次编号": voyage_id,
        "申报类型": "进出口",
        "申报港口": "东港",
        "靠港凭证编号": permit_id,
    })
    return clearance["id"]
