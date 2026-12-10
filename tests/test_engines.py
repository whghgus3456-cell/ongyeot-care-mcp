"""온곁(Ongyeot) 5대 결정론적 엔진 및 2026 법정 규정 종합 단위 테스트."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from ongyeot_mcp.catalog_2026 import (
    ANNUAL_EQUIPMENT_CAP_KRW,
    COPAY_RATES,
    EQUIPMENT_CATALOG_2026,
    GRADE_MONTHLY_CAP_2026,
    SILVER_COMMERCE_CATALOG_2026,
)
from ongyeot_mcp.engines import (
    analyze_care_log_risk_and_trend,
    audit_care_and_equipment_claim,
    optimize_home_care_plan,
    optimize_welfare_equipment_commerce,
    triage_municipality_caseload,
)

# ---------------------------------------------------------------------------
# 0. 보안·아키텍처 불변량 검증 (Zero external network, Catalog completeness)
# ---------------------------------------------------------------------------

def test_zero_network_imports_in_src() -> None:
    """src/ongyeot_mcp 하위 모든 모듈에 외부 HTTP·네트워크 클라이언트 임포트가 0건이어야 한다."""
    forbidden = {"httpx", "requests", "urllib", "aiohttp", "http", "socket"}
    src_dir = Path(__file__).resolve().parents[1] / "src" / "ongyeot_mcp"
    py_files = list(src_dir.glob("*.py"))
    assert len(py_files) >= 3

    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden, f"{path.name}에서 금지 모듈 임포트: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in forbidden, f"{path.name}에서 금지 모듈 임포트: {node.module}"


def test_catalog_has_all_2026_statutory_entries() -> None:
    assert ANNUAL_EQUIPMENT_CAP_KRW == 1_600_000
    assert len(GRADE_MONTHLY_CAP_2026) == 6
    assert len(COPAY_RATES) == 5
    assert len(EQUIPMENT_CATALOG_2026) >= 22
    assert len(SILVER_COMMERCE_CATALOG_2026) >= 5
    assert all(p.coverage_status == "비급여 민간 커머스" for p in SILVER_COMMERCE_CATALOG_2026)


# ---------------------------------------------------------------------------
# 1. Engine 1: optimize_welfare_equipment_commerce 테스트
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("grade", "expected_cap"),
    list(GRADE_MONTHLY_CAP_2026.items()),
)
@pytest.mark.parametrize(
    ("copay_tier", "expected_rate"),
    list(COPAY_RATES.items()),
)
def test_equipment_exact_krw_math_all_grades_and_copay_tiers(
    grade: str,
    expected_cap: int,
    copay_tier: str,
    expected_rate: float,
) -> None:
    res = optimize_welfare_equipment_commerce(
        grade=grade,
        copay_tier=copay_tier,
        used_equipment_amount_krw=200_000,
        remaining_months_in_year=6,
        risk_factors=["낙상위험", "복약누락", "독거"],
    )
    assert res["grade"] == grade
    assert res["copay_tier"] == copay_tier
    assert res["copay_rate"] == expected_rate
    assert res["remaining_cap_before_krw"] == 1_400_000
    assert res["selected_covered_total_krw"] <= res["remaining_cap_before_krw"]
    assert res["nhis_subsidy_krw"] + res["senior_copay_krw"] == res["selected_covered_total_krw"]
    assert res["remaining_cap_after_krw"] == (
        res["remaining_cap_before_krw"] - res["selected_covered_total_krw"]
    )
    if expected_rate == 0.0:
        assert res["senior_copay_krw"] == 0
        assert res["nhis_subsidy_krw"] == res["selected_covered_total_krw"]
    else:
        assert res["senior_copay_krw"] > 0
        # 품목별 합계 일관성 검증
        assert sum(i["senior_copay_krw"] for i in res["selected_covered_equipment"]) == res["senior_copay_krw"]
        assert sum(i["nhis_subsidy_krw"] for i in res["selected_covered_equipment"]) == res["nhis_subsidy_krw"]
    assert expected_cap == GRADE_MONTHLY_CAP_2026[grade]


def test_equipment_durable_life_block_and_expired_reeligibility() -> None:
    """목욕의자(5년 내구연한, 1년 전 구입) 차단 + 지팡이(2년 내구연한, 2년 전 구입) 재구입 허용 검증."""
    res = optimize_welfare_equipment_commerce(
        grade="3등급",
        copay_tier="일반",
        used_equipment_amount_krw=0,
        remaining_months_in_year=12,
        risk_factors=["낙상위험", "욕실위험", "보행불안"],
        prior_purchases=[
            {"item": "목욕의자", "years_ago": 1},
            {"item": "지팡이", "years_ago": 2},
        ],
    )
    selected_ids = {item["item_id"] for item in res["selected_covered_equipment"]}
    assert "bath_chair" not in selected_ids

    blocked_by_id = {b["item_id"]: b for b in res["blocked_items"]}
    assert "bath_chair" in blocked_by_id
    assert "내구연한 5년 중 1년 경과, 4년 잔여로 중복 급여 불가" in blocked_by_id["bath_chair"]["reason"]

    re_eligible_by_id = {r["item_id"]: r for r in res["re_eligible_items"]}
    assert "walking_cane" in re_eligible_by_id
    assert "내구연한 2년 만료" in re_eligible_by_id["walking_cane"]["reason"]
    assert "재구입 가능" in re_eligible_by_id["walking_cane"]["reason"]


def test_equipment_consumable_annual_qty_limit_block() -> None:
    """내구연한 없는 안전손잡이(연 10개 한도) 10개 소진 시 차단 검증."""
    res = optimize_welfare_equipment_commerce(
        grade="4등급",
        copay_tier="감경9",
        risk_factors=["낙상위험", "욕실위험"],
        prior_purchases=[{"item": "안전손잡이", "years_ago": 0.2, "qty": 10}],
    )
    selected_ids = {item["item_id"] for item in res["selected_covered_equipment"]}
    blocked_ids = {b["item_id"] for b in res["blocked_items"]}
    assert "safety_grab_bar" not in selected_ids
    assert "safety_grab_bar" in blocked_ids


def test_equipment_annual_cap_boundary_and_copay_budget_never_exceeded() -> None:
    res = optimize_welfare_equipment_commerce(
        grade="2등급",
        copay_tier="일반",
        used_equipment_amount_krw=1_350_000,
        remaining_months_in_year=6,
        risk_factors=["낙상위험", "복약누락", "욕창위험", "배회", "독거"],
        copay_budget_krw=30_000,
    )
    assert res["remaining_cap_before_krw"] == 250_000
    assert res["selected_covered_total_krw"] <= 250_000
    assert res["used_equipment_amount_krw"] + res["selected_covered_total_krw"] <= ANNUAL_EQUIPMENT_CAP_KRW
    assert res["senior_copay_krw"] <= 30_000


def test_equipment_dual_mode_breakeven_short_vs_long_months() -> None:
    """겸용 품목: 잔여 3개월 -> 대여 승리, 잔여 10개월 -> 구입 승리 검증."""
    short_res = optimize_welfare_equipment_commerce(
        grade="3등급",
        copay_tier="일반",
        remaining_months_in_year=3,
        risk_factors=["욕창위험", "문턱낙상", "우울"],
    )
    long_res = optimize_welfare_equipment_commerce(
        grade="3등급",
        copay_tier="일반",
        remaining_months_in_year=10,
        risk_factors=["욕창위험", "문턱낙상", "우울"],
    )
    short_dual = {d["item_id"]: d for d in short_res["dual_mode_comparisons"]}
    long_dual = {d["item_id"]: d for d in long_res["dual_mode_comparisons"]}

    for item_id in ("pressure_relief_mattress", "indoor_ramp", "companion_ai_robot"):
        assert short_dual[item_id]["recommended_mode"] == "rental"
        assert short_dual[item_id]["savings_vs_alternative_krw"] > 0
        assert long_dual[item_id]["recommended_mode"] == "purchase"
        assert long_dual[item_id]["savings_vs_alternative_krw"] > 0


def test_equipment_separates_non_covered_silver_commerce() -> None:
    """비급여 민간 실버 커머스는 공단 160만원 한도를 1원도 차감하지 않아야 한다."""
    res = optimize_welfare_equipment_commerce(
        grade="4등급",
        copay_tier="감경6",
        used_equipment_amount_krw=1_600_000,  # 공단 한도 0원 잔여
        remaining_months_in_year=3,
        risk_factors=["낙상위험"],
        health_conditions=["당뇨", "연하곤란", "고혈압"],
        include_silver_commerce=True,
    )
    assert res["remaining_cap_before_krw"] == 0
    assert res["selected_covered_total_krw"] == 0
    assert res["welfare_provider_revenue_krw"] == 0
    assert len(res["private_silver_commerce_recommendations"]) >= 3
    for prod in res["private_silver_commerce_recommendations"]:
        assert prod["coverage_status"] == "비급여 민간 커머스"
        assert prod["nhis_cap_deduction_krw"] == 0
    assert res["private_silver_commerce_monthly_krw"] > 0
    assert res["total_commerce_conversion_krw"] == res["private_silver_commerce_first_month_total_krw"]


# ---------------------------------------------------------------------------
# 2. Engine 2: optimize_home_care_plan 테스트
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("grade", list(GRADE_MONTHLY_CAP_2026.keys()))
def test_home_care_plan_never_exceeds_monthly_cap_for_all_grades(grade: str) -> None:
    res = optimize_home_care_plan(
        grade=grade,
        copay_tier="일반",
        care_needs=["치매", "만성질환", "목욕불편", "독거"],
        local_voucher_krw=50_000,
    )
    opt = res["optimized_plan"]
    assert res["monthly_cap_krw"] == GRADE_MONTHLY_CAP_2026[grade]
    assert opt["overage_krw"] == 0
    assert opt["monthly_total_cost_krw"] <= res["monthly_cap_krw"]
    assert opt["monthly_total_care_hours"] > 0
    assert opt["nhis_subsidy_krw"] + opt["senior_copay_before_voucher_krw"] == opt["monthly_total_cost_krw"]
    assert opt["net_out_of_pocket_krw"] == (
        opt["senior_copay_before_voucher_krw"] - opt["local_voucher_applied_krw"]
    )
    assert opt["net_out_of_pocket_krw"] >= 0
    assert len(res["integrated_care_2026_services"]) >= 2


def test_home_care_plan_detects_overage_and_saves_100pct_penalty() -> None:
    """4등급(한도 1,409,700원) 초과 요청 스케줄의 100% 자부담 페널티를 정확히 검출·절감한다."""
    # 주야간보호 8~10h 주5일(월20일 × 58,010 = 1,160,200) + 방문요양 180분 주2회(월8회 × 57,020 = 456,160)
    # 총액 = 1,616,360원 -> 한도 1,409,700원 대비 206,660원 초과!
    requested = {
        "day_night_care": {"days_per_week": 5, "duration": "8_10h"},
        "visit_care": {"sessions_per_week": 2, "minutes": 180},
    }
    res = optimize_home_care_plan(
        grade="4등급",
        copay_tier="일반",
        care_needs=["치매", "독거"],
        requested_schedule=requested,
        weeks_per_month=4,
    )
    audit = res["requested_schedule_audit"]
    assert audit is not None
    assert audit["monthly_total_cost_krw"] == 1_616_360
    assert audit["excess_over_cap_krw"] == 206_660
    assert audit["is_over_cap"] is True
    # 한도 내 15% 본인부담(211,455원) + 초과분 100%(206,660원) = 418,115원
    assert audit["copay_within_cap_krw"] == 211_455
    assert audit["total_out_of_pocket_krw"] == 418_115

    assert res["optimized_plan"]["overage_krw"] == 0
    comp = res["overage_savings_comparison"]
    assert comp is not None
    assert comp["saved_overage_penalty_krw"] == 206_660
    assert comp["net_out_of_pocket_savings_krw"] >= 206_660


# ---------------------------------------------------------------------------
# 3. Engine 3: analyze_care_log_risk_and_trend 테스트
# ---------------------------------------------------------------------------

def test_care_log_risk_monotonicity_healthy_vs_critical() -> None:
    healthy_logs = [
        {
            "date": f"2026-04-0{d}",
            "meal_pct": 90,
            "med_taken": True,
            "sleep_hours": 7.2,
            "fall_incidents": 0,
            "wandering_incidents": 0,
            "mood_score": 4,
            "bp_systolic": 122,
            "notes": "컨디션 양호",
        }
        for d in range(1, 9)
    ]
    moderate_logs = [
        {"date": "2026-04-01", "meal_pct": 85, "med_taken": True, "sleep_hours": 7.0, "fall_incidents": 0, "wandering_incidents": 0, "mood_score": 4, "bp_systolic": 128},
        {"date": "2026-04-02", "meal_pct": 80, "med_taken": True, "sleep_hours": 6.5, "fall_incidents": 0, "wandering_incidents": 0, "mood_score": 3, "bp_systolic": 135},
        {"date": "2026-04-03", "meal_pct": 70, "med_taken": False, "sleep_hours": 6.0, "fall_incidents": 1, "wandering_incidents": 0, "mood_score": 3, "bp_systolic": 144},
        {"date": "2026-04-04", "meal_pct": 65, "med_taken": False, "sleep_hours": 5.5, "fall_incidents": 0, "wandering_incidents": 0, "mood_score": 2.5, "bp_systolic": 142},
    ]
    critical_logs = [
        {"date": "2026-04-01", "meal_pct": 85, "med_taken": True, "sleep_hours": 7.0, "fall_incidents": 0, "wandering_incidents": 0, "mood_score": 4, "bp_systolic": 130},
        {"date": "2026-04-02", "meal_pct": 80, "med_taken": True, "sleep_hours": 6.8, "fall_incidents": 0, "wandering_incidents": 0, "mood_score": 3.5, "bp_systolic": 136},
        {"date": "2026-04-03", "meal_pct": 55, "med_taken": False, "sleep_hours": 4.5, "fall_incidents": 1, "wandering_incidents": 0, "mood_score": 2, "bp_systolic": 152, "notes": "화장실 앞 미끄러짐"},
        {"date": "2026-04-04", "meal_pct": 45, "med_taken": False, "sleep_hours": 4.0, "fall_incidents": 1, "wandering_incidents": 1, "mood_score": 1.5, "bp_systolic": 166, "notes": "야간 현관 배회 및 복약 거부"},
        {"date": "2026-04-05", "meal_pct": 40, "med_taken": False, "sleep_hours": 3.8, "fall_incidents": 0, "wandering_incidents": 1, "mood_score": 1.5, "bp_systolic": 162, "notes": "식사 절반 이상 남김"},
    ]

    r_healthy = analyze_care_log_risk_and_trend(healthy_logs, senior_name="김정상 어르신")
    r_moderate = analyze_care_log_risk_and_trend(moderate_logs, senior_name="이주의 어르신")
    r_critical = analyze_care_log_risk_and_trend(
        critical_logs, senior_name="박긴급 어르신", grade="3등급", living_alone=True
    )

    assert r_healthy["risk_tier"] == "정상"
    assert r_healthy["risk_score"] < 25
    assert r_healthy["urgency_sla"] == "정기 모니터링"

    assert r_healthy["risk_score"] < r_moderate["risk_score"] < r_critical["risk_score"]
    assert r_moderate["risk_tier"] in {"주의", "경고"}

    assert r_critical["risk_tier"] == "긴급개입"
    assert r_critical["risk_score"] >= 75
    assert r_critical["urgency_sla"] == "48시간 내 대면 방문"
    assert r_critical["metrics"]["consecutive_missed_med_days"] == 3
    assert r_critical["metrics"]["total_falls"] == 2
    assert r_critical["metrics"]["total_wandering"] == 2
    assert r_critical["metrics"]["meal_delta_pct"] < -20.0
    assert r_critical["metrics"]["high_bp_count"] == 3
    assert "fall_alert_system" in r_critical["recommended_equipment_ids"]
    assert "wandering_detector_gps" in r_critical["recommended_equipment_ids"]
    assert "digital_pill_dispenser" in r_critical["recommended_equipment_ids"]
    assert "guardian_notice_data" in r_critical
    assert "municipality_monitoring_report_data" in r_critical


# ---------------------------------------------------------------------------
# 4. Engine 4: triage_municipality_caseload 테스트
# ---------------------------------------------------------------------------

def test_triage_caseload_sorting_json_string_and_kpi_totals() -> None:
    cases = [
        {
            "case_id": "C-REG",
            "name": "정정기",
            "grade": "5등급",
            "copay_tier": "일반",
            "clinical_risk_score": 15,
            "days_since_last_visit": 10,
            "remaining_equipment_cap_krw": 400_000,
            "days_until_cap_expiry": 200,
        },
        {
            "case_id": "C-EXP",
            "name": "한소멸",
            "grade": "4등급",
            "copay_tier": "감경6",
            "clinical_risk_score": 20,
            "days_since_last_visit": 25,
            "remaining_equipment_cap_krw": 1_200_000,
            "days_until_cap_expiry": 20,
            "risk_factors": ["낙상위험", "복약누락"],
        },
        {
            "case_id": "C-PRI",
            "name": "최우선",
            "grade": "3등급",
            "copay_tier": "감경9",
            "clinical_risk_score": 55,
            "days_since_last_visit": 75,
            "remaining_equipment_cap_krw": 900_000,
            "days_until_cap_expiry": 45,
            "risk_factors": ["배회", "치매"],
        },
        {
            "case_id": "C-URG",
            "name": "김긴급",
            "grade": "2등급",
            "copay_tier": "기초수급",
            "clinical_risk_score": 88,
            "days_since_last_visit": 95,
            "remaining_equipment_cap_krw": 1_600_000,
            "days_until_cap_expiry": 15,
            "living_alone": True,
            "risk_factors": ["낙상위험", "배회", "복약누락"],
        },
    ]

    # JSON 문자열 입력 호환성 검증
    res = triage_municipality_caseload(json.dumps(cases, ensure_ascii=False), max_daily_visits=2)
    assert res["total_cases"] == 4
    assert res["tier_counts"]["긴급개입(48시간내)"] == 1
    assert res["tier_counts"]["우선방문(금주내)"] == 1
    assert res["tier_counts"]["한도소멸임박_매칭대상(30일내)"] == 1
    assert res["tier_counts"]["정기관리"] == 1

    ordered_ids = [c["case_id"] for c in res["prioritized_cases"]]
    assert ordered_ids == ["C-URG", "C-PRI", "C-EXP", "C-REG"]

    # 소멸 임박(<=60일): C-URG(1,600,000) + C-PRI(900,000) + C-EXP(1,200,000) = 3,700,000원
    assert res["total_expiring_benefit_at_risk_krw"] == 3_700_000
    assert res["estimated_commerce_revenue_opportunity_krw"] > 0
    assert (
        res["estimated_nhis_subsidy_total_krw"] + res["estimated_senior_copay_total_krw"]
        == res["estimated_commerce_revenue_opportunity_krw"]
    )
    assert len(res["weekly_visit_schedule"]) == 2  # 3건 actionable, 일 2건 -> 2일 슬롯


# ---------------------------------------------------------------------------
# 5. Engine 5: audit_care_and_equipment_claim 테스트
# ---------------------------------------------------------------------------

def test_audit_claim_pass_on_compliant_claim() -> None:
    res = audit_care_and_equipment_claim(
        grade="3등급",
        copay_tier="감경9",
        planned_home_care_schedule={
            "day_night_care": {"days_per_week": 4, "duration": "8_10h"},  # 16 * 59,640 = 954,240
            "visit_bath": {"sessions_per_month": 4, "bath_type": "가정내"},  # 4 * 80,230 = 320,920
        },
        used_equipment_amount_krw=200_000,
        planned_equipment_items=[
            {"item": "낙상알림시스템[스마트 예비급여]", "mode": "purchase", "qty": 1},
            {"item": "디지털 복약알림기[스마트 예비급여]", "mode": "purchase", "qty": 1},
            {"item": "실내용 경사로", "mode": "rental", "months": 3},
        ],
        prior_purchases=[{"item": "지팡이", "years_ago": 3}],
        remaining_months_in_year=3,
    )
    assert res["gate_status"] == "PASS"
    assert res["violation_count"] == 0
    assert res["avoided_overpayment_krw"] == 0


def test_audit_claim_blocks_all_statutory_violations() -> None:
    res = audit_care_and_equipment_claim(
        grade="5등급",  # 월 한도 1,208,900원
        copay_tier="일반",
        planned_home_care_cost_krw=1_508_900,  # 300,000원 초과
        used_equipment_amount_krw=1_300_000,
        planned_equipment_items=[
            {"item": "목욕의자", "mode": "purchase", "qty": 1},  # 내구연한 중복 (1년 전 구입)
            {"item": "전동침대", "mode": "purchase", "qty": 1},  # 대여 전용을 구입 청구 오류
            {"item": "안전손잡이", "mode": "purchase", "qty": 4},  # 기사용 8개 + 4개 > 연 10개 한도
            {"item": "욕창예방매트리스", "mode": "purchase", "qty": 1},  # 잔여 3개월 대여 대비 비최적
        ],
        prior_purchases=[
            {"item": "목욕의자", "years_ago": 1},
            {"item": "안전손잡이", "years_ago": 0.3, "qty": 8},
        ],
        remaining_months_in_year=3,
    )
    assert res["gate_status"] == "BLOCK"
    codes = {v["code"] for v in res["violations"]}
    assert "HOME_CARE_CAP_EXCEEDED" in codes
    assert "EQUIPMENT_ANNUAL_CAP_EXCEEDED" in codes
    assert "DURABLE_LIFE_DUPLICATE" in codes
    assert "INVALID_EQUIPMENT_MODE" in codes
    assert "ANNUAL_QTY_LIMIT_EXCEEDED" in codes
    assert "SUBOPTIMAL_DUAL_MODE" in codes
    assert res["avoided_overpayment_krw"] > 300_000


# ---------------------------------------------------------------------------
# 6. 공모전 대표 E2E 3대 시나리오 통합 검증
# ---------------------------------------------------------------------------

def test_competition_scenario_1_expiring_benefit_rescue_and_commerce() -> None:
    """시나리오 1: 독거 3등급(감경9%) 연말 잔여 3개월 복지용구 소멸 구제 + 비급여 케어식단 + 감사 PASS."""
    opt = optimize_welfare_equipment_commerce(
        grade="3등급",
        copay_tier="감경9",
        used_equipment_amount_krw=400_000,
        remaining_months_in_year=3,
        risk_factors=["낙상위험", "복약누락", "독거", "욕실위험"],
        health_conditions=["당뇨", "고혈압"],
        prior_purchases=[
            {"item": "목욕의자", "years_ago": 1},
            {"item": "지팡이", "years_ago": 2},
        ],
        smart_priority=True,
        include_silver_commerce=True,
    )
    assert opt["remaining_cap_before_krw"] == 1_200_000
    assert opt["selected_covered_total_krw"] <= 1_200_000
    assert opt["rescued_expiring_benefit_krw"] > 500_000
    assert any(b["item_id"] == "bath_chair" for b in opt["blocked_items"])
    assert any(r["item_id"] == "walking_cane" for r in opt["re_eligible_items"])
    assert opt["private_silver_commerce_monthly_krw"] > 0

    # 추천 결과를 그대로 감사 게이트에 넣으면 100% PASS여야 한다
    claim_items = [
        {
            "item_id": item["item_id"],
            "mode": item["recommended_mode"],
            "qty": 1,
            "months": 3,
        }
        for item in opt["selected_covered_equipment"]
    ]
    audit = audit_care_and_equipment_claim(
        grade="3등급",
        copay_tier="감경9",
        used_equipment_amount_krw=400_000,
        planned_equipment_items=claim_items,
        prior_purchases=[
            {"item": "목욕의자", "years_ago": 1},
            {"item": "지팡이", "years_ago": 2},
        ],
        remaining_months_in_year=3,
    )
    assert audit["gate_status"] == "PASS"
    assert audit["violation_count"] == 0


def test_competition_scenario_2_care_log_escalation_to_care_plan_and_equipment() -> None:
    """시나리오 2: 14일 케어로그 급격 악화 -> 긴급개입 -> 추천 태그로 복지용구 + 재가플랜 자동 연동."""
    logs = []
    for day in range(1, 15):
        if day <= 7:
            logs.append(
                {
                    "date": f"2026-05-{day:02d}",
                    "meal_pct": 85,
                    "med_taken": True,
                    "sleep_hours": 7.0,
                    "fall_incidents": 0,
                    "wandering_incidents": 0,
                    "mood_score": 4,
                    "bp_systolic": 130,
                }
            )
        else:
            logs.append(
                {
                    "date": f"2026-05-{day:02d}",
                    "meal_pct": 48,
                    "med_taken": day < 11,  # 11~14일 4일 연속 복약 누락
                    "sleep_hours": 4.2,
                    "fall_incidents": 1 if day in (9, 13) else 0,
                    "wandering_incidents": 1 if day == 12 else 0,
                    "mood_score": 2,
                    "bp_systolic": 162 if day >= 12 else 146,
                    "notes": "야간 거실 배회 및 어지럼증 호소" if day == 12 else "",
                }
            )

    risk = analyze_care_log_risk_and_trend(
        logs=logs,
        senior_name="이순자 어르신",
        grade="4등급",
        living_alone=True,
    )
    assert risk["risk_tier"] == "긴급개입"
    assert risk["urgency_sla"] == "48시간 내 대면 방문"

    # 감지된 위험 태그를 복지용구 최적화 및 재가케어플랜에 체이닝
    equip = optimize_welfare_equipment_commerce(
        grade="4등급",
        copay_tier="일반",
        used_equipment_amount_krw=0,
        remaining_months_in_year=6,
        risk_factors=risk["recommended_risk_tags"],
    )
    assert equip["selected_covered_total_krw"] > 0
    assert any(i["is_smart_device"] for i in equip["selected_covered_equipment"])

    plan = optimize_home_care_plan(
        grade="4등급",
        copay_tier="일반",
        care_needs=risk["recommended_risk_tags"],
        requested_schedule={
            "day_night_care": {"days_per_week": 5, "duration": "10_13h"},
            "visit_care": {"sessions_per_week": 3, "minutes": 120},
        },
    )
    assert plan["requested_schedule_audit"]["is_over_cap"] is True
    assert plan["optimized_plan"]["overage_krw"] == 0
    assert plan["overage_savings_comparison"]["saved_overage_penalty_krw"] > 0


def test_competition_scenario_3_municipality_10_case_batch_triage() -> None:
    """시나리오 3: 지자체 통합돌봄 전담팀 10명 일괄 트리아지·매출기회·주간방문표 검증."""
    cases = [
        {"case_id": f"JN-{i:02d}", "name": f"어르신{i}", "grade": grade, "copay_tier": copay,
         "clinical_risk_score": score, "days_since_last_visit": gap,
         "remaining_equipment_cap_krw": cap, "days_until_cap_expiry": exp,
         "living_alone": alone, "risk_factors": risks}
        for i, (grade, copay, score, gap, cap, exp, alone, risks) in enumerate(
            [
                ("2등급", "기초수급", 90, 92, 1_500_000, 18, True, ["낙상위험", "배회", "복약누락"]),
                ("3등급", "감경6", 78, 45, 1_100_000, 25, True, ["낙상위험", "독거"]),
                ("4등급", "일반", 68, 35, 800_000, 40, True, ["복약누락", "고혈압"]),
                ("3등급", "감경9", 56, 70, 950_000, 50, False, ["욕실위험", "보행불안"]),
                ("4등급", "일반", 30, 88, 600_000, 120, False, ["치매"]),
                ("4등급", "감경9", 22, 20, 1_400_000, 14, True, ["낙상위험", "복약누락"]),
                ("5등급", "일반", 18, 15, 1_000_000, 28, False, ["보행불안"]),
                ("인지지원등급", "감경6", 20, 25, 700_000, 55, False, ["인지저하"]),
                ("5등급", "일반", 12, 10, 500_000, 190, False, ["보행불안"]),
                ("4등급", "일반", 10, 5, 200_000, 240, False, ["관절통"]),
            ],
            start=1,
        )
    ]
    res = triage_municipality_caseload(cases, max_daily_visits=3)
    assert res["total_cases"] == 10
    assert res["tier_counts"]["긴급개입(48시간내)"] == 3
    assert res["tier_counts"]["우선방문(금주내)"] == 2
    assert res["tier_counts"]["한도소멸임박_매칭대상(30일내)"] == 3
    assert res["tier_counts"]["정기관리"] == 2
    assert res["prioritized_cases"][0]["case_id"] == "JN-01"
    assert res["total_expiring_benefit_at_risk_krw"] == (
        1_500_000 + 1_100_000 + 800_000 + 950_000 + 1_400_000 + 1_000_000 + 700_000
    )
    assert res["estimated_commerce_revenue_opportunity_krw"] > 3_000_000
    assert len(res["weekly_visit_schedule"]) == 3  # 8명 actionable, 일 3명 -> 3일 슬롯


# ---------------------------------------------------------------------------
# 7. 경계값·성능·오류 처리 엣지 케이스 검증
# ---------------------------------------------------------------------------

def test_edge_cases_empty_risks_100_cases_unsorted_logs_and_validation() -> None:
    # 1) risk_factors 미지정(22품목 전체 분기한정법) 빠른 완료 및 한도 준수
    res_all = optimize_welfare_equipment_commerce(
        grade="1등급",
        copay_tier="기초수급",
        used_equipment_amount_krw=0,
        remaining_months_in_year=12,
        risk_factors=None,
    )
    assert 0 < res_all["selected_covered_total_krw"] <= ANNUAL_EQUIPMENT_CAP_KRW
    assert res_all["senior_copay_krw"] == 0

    # 2) 100명 최대 배치 트리아지 정상 동작
    hundred_cases = [
        {
            "case_id": f"M-{i:03d}",
            "name": f"대상자{i}",
            "grade": ["1등급", "2등급", "3등급", "4등급", "5등급", "인지지원등급"][i % 6],
            "copay_tier": ["일반", "감경9", "감경6", "기초수급"][i % 4],
            "clinical_risk_score": (i * 13) % 100,
            "days_since_last_visit": (i * 7) % 110,
            "remaining_equipment_cap_krw": ((i % 8) + 1) * 200_000,
            "days_until_cap_expiry": (i * 5) % 120 + 5,
            "living_alone": i % 3 == 0,
        }
        for i in range(100)
    ]
    batch_res = triage_municipality_caseload(hundred_cases, max_daily_visits=5)
    assert batch_res["total_cases"] == 100
    assert sum(batch_res["tier_counts"].values()) == 100

    # 3) 역순 날짜 케어로그 자동 정렬 및 1일 단건 로그 안전 처리
    unsorted = analyze_care_log_risk_and_trend(
        logs=[
            {"date": "2026-06-02", "meal_pct": 50, "med_taken": "false", "sleep_hours": 4.0},
            {"date": "2026-06-01", "meal_pct": 90, "med_taken": "true", "sleep_hours": 7.0},
        ]
    )
    assert unsorted["metrics"]["meal_delta_pct"] == -40.0
    assert unsorted["metrics"]["period"].startswith("2026-06-01 ~ 2026-06-02")

    single = analyze_care_log_risk_and_trend(
        logs=[{"date": "2026-06-01", "meal_pct": 85, "med_taken": True, "sleep_hours": 7.0}]
    )
    assert single["risk_tier"] == "정상"

    # 4) 잘못된 입력 예외 검증
    with pytest.raises(ValueError, match="장기요양 등급"):
        optimize_welfare_equipment_commerce(grade="9등급", copay_tier="일반")
    with pytest.raises(ValueError, match="본인부담 구분"):
        optimize_home_care_plan(grade="3등급", copay_tier="무효")
    with pytest.raises(ValueError, match="최소 1건"):
        analyze_care_log_risk_and_trend(logs=[])
    with pytest.raises(ValueError, match="100명 이하"):
        triage_municipality_caseload(hundred_cases + [hundred_cases[0]])

