"""온곁(Ongyeot) Stateless Streamable HTTP MCP 서버.

- 공식 MCP SDK (`FastMCP(..., stateless_http=True, json_response=True)`) 기반.
- 외부 네트워크 호출 및 파일 영속화 0건 (100% stateless).
- 주요 엔드포인트:
  - `POST /mcp` (표준 MCP 2025-03-26 Streamable HTTP)
  - `POST /` (내부적으로 `/mcp`로 투명 재작성하여 프록시·플랫폼 경로 차이 방지)
  - `GET /health`, `GET /` (헬스체크 200 OK JSON)
"""

from __future__ import annotations

import json
import os
import re
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ongyeot_mcp.engines import (
    analyze_care_log_risk_and_trend as _analyze_care_log_risk_and_trend,
    audit_care_and_equipment_claim as _audit_care_and_equipment_claim,
    optimize_home_care_plan as _optimize_home_care_plan,
    optimize_welfare_equipment_commerce as _optimize_welfare_equipment_commerce,
    triage_municipality_caseload as _triage_municipality_caseload,
)

SERVICE_NAME = "ongyeot-care-mcp"
MCP_ENDPOINT = "/mcp"

_HEALTH_PAYLOAD = {
    "status": "ok",
    "service": SERVICE_NAME,
    "mcp_endpoint": MCP_ENDPOINT,
}


def _to_korean_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


_PRIOR_SHORTHAND_RE = re.compile(
    r"^\s*([^:,]+?)\s*(?::|\s+)\s*(\d+(?:\.\d+)?)\s*(?:년\s*전|년전|년|yrs?|y)?\s*$",
    re.IGNORECASE,
)


def _parse_optional_tribool(value: str) -> bool | None:
    cleaned = str(value or "").strip().lower()
    if cleaned in {"true", "1", "yes", "y", "예"}:
        return True
    if cleaned in {"false", "0", "no", "n", "아니오"}:
        return False
    return None


def _parse_prior_purchases_arg(raw: str) -> list[dict[str, Any]] | str | None:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith(("[", "{")):
        return cleaned
    parsed: list[dict[str, Any]] = []
    for part in cleaned.split(","):
        part_s = part.strip()
        if not part_s:
            continue
        m = _PRIOR_SHORTHAND_RE.match(part_s)
        if m:
            parsed.append({"item": m.group(1).strip(), "years_ago": float(m.group(2))})
        else:
            parsed.append({"item": part_s, "years_ago": 0.0})
    return parsed or None


def _compact_equipment_result(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("status") != "ok":
        return data
    items = []
    for i in data.get("selected_covered_equipment", []):
        row: dict[str, Any] = {
            "item": i["name_ko"],
            "mode": i["recommended_mode"],
            "cost": i["cap_cost_krw"],
            "nhis": i["nhis_subsidy_krw"],
            "copay": i["senior_copay_krw"],
            "rate": i["applied_copay_rate"],
        }
        if i["is_pilot_benefit"]:
            row["pilot"] = True
        items.append(row)
    return {
        "status": data["status"],
        "grade": data["grade"],
        "copay_tier": data["copay_tier"],
        "remaining_cap_before_krw": data["remaining_cap_before_krw"],
        "selected_covered_total_krw": data["selected_covered_total_krw"],
        "nhis_subsidy_krw": data["nhis_subsidy_krw"],
        "senior_copay_krw": data["senior_copay_krw"],
        "remaining_cap_after_krw": data["remaining_cap_after_krw"],
        "cap_utilization_pct": data["cap_utilization_pct"],
        "pilot_region_check_12_districts": data["pilot_region_confirmation_required"],
        "private_silver_monthly_krw": data["private_silver_commerce_monthly_krw"],
        "private_silver_onetime_krw": data["private_silver_commerce_one_time_krw"],
        "private_silver_first_month_krw": data["private_silver_commerce_first_month_total_krw"],
        "total_commerce_conversion_krw": data["total_commerce_conversion_krw"],
        "selected_covered_equipment": items,
        "blocked_items": [
            {"item_id": b["item_id"], "name": b["name_ko"], "reason": b["reason"]}
            for b in data.get("blocked_items", [])
        ],
        "re_eligible_items": [
            {"item_id": r["item_id"], "name": r["name_ko"], "reason": r["reason"]}
            for r in data.get("re_eligible_items", [])
        ],
        "confirmation_needed_0_registered": [
            c["name_ko"] for c in data.get("confirmation_needed_items", [])
        ],
        "dual_mode_comparisons": [
            {
                "item": d["name_ko"],
                "buy": d["purchase_price_krw"],
                "rent": d["rental_total_for_remaining_months_krw"],
                "rec": d["recommended_mode"],
            }
            for d in data.get("dual_mode_comparisons", [])
        ],
        "private_silver_commerce": [
            {
                "item": p["name_ko"],
                "type": p["billing_type"],
                "price": p["price_krw"],
                "unit": p["unit_description"],
            }
            for p in data.get("private_silver_commerce_recommendations", [])
        ],
        "notice": "공단 급여(연 160만원)와 비급여 민간 실버 커머스(공단 한도 차감 0원) 분리 안내",
    }


def _compact_home_care_result(data: dict[str, Any]) -> dict[str, Any]:
    req = data.get("requested_schedule_audit")
    compact_req = None
    if isinstance(req, dict):
        compact_req = {
            "monthly_total_cost_krw": req["monthly_total_cost_krw"],
            "monthly_total_care_hours": req["monthly_total_care_hours"],
            "base_monthly_cap_krw": req["base_monthly_cap_krw"],
            "effective_monthly_cap_krw": req["effective_monthly_cap_krw"],
            "effective_cap_if_additional_applied_krw": req["effective_cap_if_additional_applied_krw"],
            "excess_over_cap_krw": req["excess_over_cap_krw"],
            "excess_if_additional_cap_applied_krw": req["excess_if_additional_cap_applied_krw"],
            "is_over_cap": req["is_over_cap"],
            "nhis_subsidy_krw": req["nhis_subsidy_krw"],
            "total_out_of_pocket_krw": req["total_out_of_pocket_krw"],
            "ineligible_services": req.get("ineligible_services", []),
        }
    opt = data.get("optimized_plan") or {}
    compact_opt = {
        "line_items": [
            {
                "service": li["service"],
                "unit": li["tier_or_unit"],
                "sessions": li["monthly_sessions"],
                "cost": li["monthly_cost_krw"],
                "hrs": li["monthly_care_hours"],
            }
            for li in opt.get("line_items", [])
        ],
        "monthly_total_cost_krw": opt["monthly_total_cost_krw"],
        "monthly_total_care_hours": opt["monthly_total_care_hours"],
        "overage_krw": opt["overage_krw"],
        "remaining_cap_krw": opt["remaining_cap_krw"],
        "cap_utilization_pct": opt["cap_utilization_pct"],
        "nhis_subsidy_krw": opt["nhis_subsidy_krw"],
        "net_out_of_pocket_krw": opt["net_out_of_pocket_krw"],
    }
    return {
        "grade": data["grade"],
        "copay_tier": data["copay_tier"],
        "copay_rate": data["copay_rate"],
        "base_monthly_cap_krw": data["base_monthly_cap_krw"],
        "monthly_cap_krw": data["monthly_cap_krw"],
        "effective_cap_if_additional_applied_krw": data["effective_cap_if_additional_applied_krw"],
        "additional_cap_applied": data["additional_cap_applied"],
        "requested_schedule_audit": compact_req,
        "optimized_plan": compact_opt,
        "overage_savings_comparison": data.get("overage_savings_comparison"),
        "integrated_care_2026_services": [
            f"{s['pillar']}:{s['name_ko']}"
            for s in data.get("integrated_care_2026_services", [])
        ],
    }


def _compact_care_log_result(data: dict[str, Any]) -> dict[str, Any]:
    muni = data.get("municipality_monitoring_report_data") or {}
    return {
        "senior_name": data["senior_name"],
        "grade": data.get("grade"),
        "living_alone": data["living_alone"],
        "risk_score": data["risk_score"],
        "risk_tier": data["risk_tier"],
        "urgency_sla": data["urgency_sla"],
        "metrics": data["metrics"],
        "triggered_rules": data["triggered_rules"],
        "recommended_equipment_names": [
            d.get("name_ko") for d in data.get("recommended_equipment_details", [])
        ],
        "recommended_integrated_care_pillars": muni.get("recommended_integrated_care_pillars"),
        "legal_basis": muni.get("legal_basis"),
    }


def _compact_triage_result(data: dict[str, Any]) -> dict[str, Any]:
    compact_sched = []
    for d in data.get("weekly_visit_schedule", []):
        if isinstance(d, dict):
            visits = d.get("visits") or d.get("cases") or []
            compact_sched.append(
                {
                    "day": d.get("day") or d.get("day_label"),
                    "visits": [
                        f"{v.get('case_id','')} {v.get('senior_name', v.get('name',''))}({v.get('triage_tier','')})"
                        if isinstance(v, dict)
                        else str(v)
                        for v in visits
                    ],
                }
            )
    return {
        "total_cases": data["total_cases"],
        "weekly_visit_capacity": data["weekly_visit_capacity"],
        "tier_counts": data["tier_counts"],
        "total_expiring_benefit_at_risk_krw": data["total_expiring_benefit_at_risk_krw"],
        "estimated_commerce_revenue_opportunity_krw": data["estimated_commerce_revenue_opportunity_krw"],
        "estimated_nhis_subsidy_total_krw": data["estimated_nhis_subsidy_total_krw"],
        "estimated_senior_copay_total_krw": data["estimated_senior_copay_total_krw"],
        "capacity_overflow_warning": data.get("capacity_overflow_warning"),
        "prioritized_cases": [
            {
                "rank": c["priority_rank"],
                "case_id": c["case_id"],
                "name": c["senior_name"],
                "grade": c["grade"],
                "tier": c["triage_tier"],
                "day": c["assigned_day"],
                "score": c["composite_priority_score"],
                "cap_krw": c["remaining_equipment_cap_krw"],
                "d_day": c["days_until_cap_expiry"],
                "comm_krw": c["estimated_commerce_revenue_krw"],
                "copay_krw": c["estimated_senior_copay_krw"],
            }
            for c in data.get("prioritized_cases", [])
        ],
        "weekly_visit_schedule": compact_sched,
    }


def _compact_audit_result(data: dict[str, Any]) -> dict[str, Any]:
    hc = data.get("home_care_summary") or {}
    compact_hc = {
        k: hc.get(k)
        for k in (
            "base_monthly_cap_krw",
            "applied_monthly_cap_krw",
            "planned_monthly_cost_krw",
            "excess_over_cap_krw",
            "final_copay_krw",
            "nhis_subsidy_krw",
            "additional_cap_applied",
        )
        if k in hc
    }
    return {
        "gate_status": data["gate_status"],
        "grade": data["grade"],
        "copay_tier": data["copay_tier"],
        "copay_rate": data["copay_rate"],
        "pilot_region_confirmation_required": data["pilot_region_confirmation_required"],
        "home_care_summary": compact_hc,
        "equipment_summary": data.get("equipment_summary"),
        "original_final_copay_krw": data["original_final_copay_krw"],
        "corrected_final_copay_krw": data["corrected_final_copay_krw"],
        "avoided_overpayment_krw": data["avoided_overpayment_krw"],
        "violation_count": data["violation_count"],
        "review_required_count": data["review_required_count"],
        "violations": data.get("violations", []),
        "review_required_findings": data.get("review_required_findings", []),
        "warnings": data.get("warnings", []),
        "summary_message": data["summary_message"],
    }


def create_mcp_server() -> FastMCP:
    """5개 온곁 도구가 등록된 무상태(Stateless) FastMCP 서버 인스턴스를 생성한다."""
    mcp = FastMCP(
        name=SERVICE_NAME,
        instructions=(
            "온곁(2026 돌봄통합지원 × 실버·복지용구 커머스 통합 케어 OS) MCP 서버입니다. "
            "2026년 보건복지부·국민건강보험공단 법정 수가, 월 재가급여 한도, 연 160만원 복지용구 한도, "
            "내구연한·연간수량 제한 규정을 100% 결정론적으로 계산합니다."
        ),
        host="0.0.0.0",
        port=8000,
        stateless_http=True,
        json_response=True,
        streamable_http_path=MCP_ENDPOINT,
        # KakaoCloud 배포 시 동적 프록시 Host 헤더를 허용하기 위해 SDK DNS 리바인딩 보호를 비활성화하고,
        # 대신 _OngyeotMCPGateway에서 MCP 2025-03-26 사양에 맞는 명시적 Origin 헤더 검증을 강제한다.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @mcp.tool(
        name="optimize_welfare_equipment_commerce",
        description=(
            "2026년 장기요양 복지용구 연간 160만원 공단 급여 한도 내에서 내구연한·연간수량 중복을 차단하고, "
            "겸용 품목의 구입·대여 손익분기를 비교해 임상 위험 커버 효용을 극대화하는 최적 복지용구 조합을 계산합니다. "
            "예비급여 시범사업 품목은 일반 30% 본인부담률과 12개 시군구 확인 조건을 적용하며, "
            "당뇨·연하곤란·낙상 등 비급여 민간 실버 커머스 상품은 공단 한도와 엄격히 분리하여 별도 추천합니다."
        ),
    )
    def optimize_welfare_equipment_commerce(
        grade: Annotated[
            str,
            Field(description='어르신 장기요양 등급 (예: "1등급", "2등급", "3등급", "4등급", "5등급", "인지지원등급")'),
        ],
        copay_tier: Annotated[
            str,
            Field(description='본인부담률 구분 ("일반"[15%], "감경9"[9%], "감경6"[6%], "기초수급"[0%], "기초의료급여"[0%], "기타의료급여"[6%])'),
        ],
        used_equipment_amount_krw: Annotated[
            int,
            Field(description="당해 개인별 적용구간 내 이미 사용한 복지용구 총 급여비용(공단부담금+본인부담금 합산, 원). 기본값 0"),
        ] = 0,
        remaining_months_in_year: Annotated[
            int,
            Field(description="복지용구 개인별 연간 적용구간 잔여 개월 수(1~12). 겸용 품목 구입 vs 대여 손익분기 계산에 사용. 기본값 12"),
        ] = 12,
        risk_factors: Annotated[
            str,
            Field(description='어르신 임상·생활 위험 요인 쉼표 구분 문자열 또는 JSON 배열 문자열 (예: "낙상위험,복약누락,치매,독거")'),
        ] = "",
        prior_purchases: Annotated[
            str,
            Field(
                description=(
                    "과거 복지용구 구입·대여 이력 JSON 배열 문자열 또는 단축 문자열. "
                    '예: [{"item":"목욕의자","years_ago":1},{"item":"지팡이","years_ago":2}] 또는 "목욕의자:1,지팡이:2". '
                    "내구연한 중복 차단 및 만료 재구입 가능 여부를 자동 판정합니다."
                )
            ),
        ] = "",
        smart_priority: Annotated[
            bool,
            Field(description="스마트 복지용구 및 예비급여 기기(디지털 복약알림기, GPS 배회감지기 등) 우선 추천 가중치 부여 여부. 기본값 True"),
        ] = True,
        copay_budget_krw: Annotated[
            int,
            Field(description="보호자·어르신이 감당 가능한 최대 본인부담금 예산 상한(원). 0이면 제한 없음"),
        ] = 0,
        include_silver_commerce: Annotated[
            bool,
            Field(description="비급여 민간 실버 커머스(당뇨·저염 케어식단, 고관절 팬츠 등)를 공단 한도와 분리해 함께 추천할지 여부. 기본값 True"),
        ] = True,
        health_conditions: Annotated[
            str,
            Field(description='만성질환·건강상태 쉼표 구분 문자열 또는 JSON 배열 문자열 (예: "당뇨,고혈압")'),
        ] = "",
        exclude_items: Annotated[
            str,
            Field(description="추천에서 제외할 복지용구 품목명 또는 ID 쉼표 구분 문자열"),
        ] = "",
    ) -> str:
        """2026년 복지용구 연간 160만원 한도 및 비급여 실버 커머스 최적 조합을 산출합니다."""
        result = _optimize_welfare_equipment_commerce(
            grade=grade,
            copay_tier=copay_tier,
            used_equipment_amount_krw=used_equipment_amount_krw,
            remaining_months_in_year=remaining_months_in_year,
            risk_factors=risk_factors or None,
            prior_purchases=_parse_prior_purchases_arg(prior_purchases),
            smart_priority=smart_priority,
            copay_budget_krw=copay_budget_krw if copay_budget_krw > 0 else None,
            include_silver_commerce=include_silver_commerce,
            health_conditions=health_conditions or None,
            exclude_items=exclude_items or None,
        )
        return _to_korean_json(_compact_equipment_result(result))

    @mcp.tool(
        name="optimize_home_care_plan",
        description=(
            "2026년 장기요양 등급별 월 재가급여 한도와 법정 수가표(주야간보호·방문요양·방문간호·방문목욕)를 기반으로 "
            "한도 초과 0원(100% 본인부담 페널티 차단) 최적 월간 케어플랜을 설계합니다. "
            "인지지원등급 일반 방문요양 제한 및 주야간보호 월 15일(8시간+) 이용 시 10%/20% 추가한도 요건을 반영합니다."
        ),
    )
    def optimize_home_care_plan(
        grade: Annotated[
            str,
            Field(description='어르신 장기요양 등급 ("1등급", "2등급", "3등급", "4등급", "5등급", "인지지원등급")'),
        ],
        copay_tier: Annotated[
            str,
            Field(description='본인부담률 구분 ("일반"[15%], "감경9"[9%], "감경6"[6%], "기초수급"[0%], "기초의료급여"[0%], "기타의료급여"[6%])'),
        ],
        care_needs: Annotated[
            str,
            Field(description='돌봄 필요 요인 쉼표 구분 문자열 또는 JSON 배열 문자열 (예: "치매,당뇨,목욕불편,독거")'),
        ] = "",
        prefer_day_night_care: Annotated[
            bool,
            Field(description="주야간보호(데이케어) 우선 편성 여부. 와상·보행불가 시 자동으로 방문 중심 편성. 기본값 True"),
        ] = True,
        need_visit_nurse: Annotated[
            str,
            Field(description='방문간호 포함 여부 ("true", "false", "auto"). 기본값 "auto"'),
        ] = "auto",
        need_visit_bath: Annotated[
            str,
            Field(description='방문목욕 포함 여부 ("true", "false", "auto"). 기본값 "auto"'),
        ] = "auto",
        requested_schedule: Annotated[
            str,
            Field(
                description=(
                    "사전 점검할 희망 주간·월간 스케줄 JSON 객체 문자열. "
                    '예: {"day_night_care":{"days_per_week":5,"duration":"8_10h"},'
                    '"visit_care":{"sessions_per_week":2,"minutes":180},'
                    '"visit_bath":{"sessions_per_month":4,"bath_type":"차량내"},'
                    '"visit_nurse":{"sessions_per_month":4,"duration":"60분미만"}}'
                )
            ),
        ] = "",
        local_voucher_krw: Annotated[
            int,
            Field(description="지자체 돌봄 바우처 추가 지원액(원). 본인부담금에서 추가 차감. 기본값 0"),
        ] = 0,
        weeks_per_month: Annotated[
            int,
            Field(description="주간 스케줄 월 환산 기준 주 수(1~5). 기본값 4"),
        ] = 4,
        apply_day_night_additional_cap: Annotated[
            bool,
            Field(description="주야간보호 월 15일 이상(1일 8시간 이상) 이용 시 1·2등급 +10%, 3~5등급 +20% 추가 월 한도 적용 여부. 기본값 False"),
        ] = False,
    ) -> str:
        """2026년 재가급여 월 한도 내 최적 케어플랜 및 돌봄통합지원 연계안을 산출합니다."""
        result = _optimize_home_care_plan(
            grade=grade,
            copay_tier=copay_tier,
            care_needs=care_needs or None,
            prefer_day_night_care=prefer_day_night_care,
            need_visit_nurse=_parse_optional_tribool(need_visit_nurse),
            need_visit_bath=_parse_optional_tribool(need_visit_bath),
            requested_schedule=requested_schedule or None,
            local_voucher_krw=local_voucher_krw,
            weeks_per_month=weeks_per_month,
            apply_day_night_additional_cap=apply_day_night_additional_cap,
        )
        return _to_korean_json(_compact_home_care_result(result))

    @mcp.tool(
        name="analyze_care_log_risk_and_trend",
        description=(
            "요양보호사가 기록한 일일 케어로그 시계열(식사율·복약·수면·낙상·배회·정서·혈압)을 결정론적으로 분석하여 "
            "전반기 대비 후반기 악화 추이, 연속 복약 누락일, 사건별 최소 위험등급 하한선이 반영된 가중 위험점수(0~100), "
            "위험등급(정상/주의/경고/긴급개입), 대응 SLA, 후속 스마트 복지용구 추천, "
            "보호자 알림장 데이터 및 지자체 통합돌봄 3개월 모니터링 보고서 데이터를 동시에 생성합니다."
        ),
    )
    def analyze_care_log_risk_and_trend(
        logs: Annotated[
            str,
            Field(
                description=(
                    "일일 케어로그 JSON 배열 문자열. "
                    '예: [{"date":"2026-04-01","meal_pct":85,"med_taken":true,"sleep_hours":7.0,'
                    '"fall_incidents":0,"wandering_incidents":0,"mood_score":4,"bp_systolic":128}]'
                )
            ),
        ],
        senior_name: Annotated[
            str,
            Field(description='어르신 성함 또는 호칭 (예: "김영숙 어르신"). 기본값 "어르신"'),
        ] = "어르신",
        grade: Annotated[
            str,
            Field(description='어르신 장기요양 등급 (선택 입력, 예: "4등급", 없으면 빈 문자열)'),
        ] = "",
        living_alone: Annotated[
            bool,
            Field(description="독거 어르신 여부. 위험 징후 존재 시 응급 취약 가산 점수 적용. 기본값 False"),
        ] = False,
    ) -> str:
        """케어로그 시계열 위험 분석·보호자 알림장·지자체 모니터링 보고서 데이터를 산출합니다."""
        result = _analyze_care_log_risk_and_trend(
            logs=logs,
            senior_name=senior_name,
            grade=grade or None,
            living_alone=living_alone,
        )
        return _to_korean_json(_compact_care_log_result(result))

    @mcp.tool(
        name="triage_municipality_caseload",
        description=(
            "지자체 통합돌봄 전담부서 또는 재가센터가 관리하는 다수 어르신(1~100명)의 데이터를 일괄 분석하여 "
            "임상 위험도, 방문 공백(3개월 모니터링 기준), 복지용구 연 160만원 한도 소멸 임박도를 종합 점수화합니다. "
            "긴급개입(당일즉시)·우선방문(48시간내)·한도소멸임박_매칭대상(30일내)·정기관리 4단계 분류, "
            "소멸 위기 급여액·커머스 전환 매출 기회·주간 방문 스케줄 및 수용량 초과 경고를 일괄 산출합니다."
        ),
    )
    def triage_municipality_caseload(
        cases: Annotated[
            str,
            Field(
                description=(
                    "어르신 사례 JSON 배열 문자열(최대 100명). "
                    '각 항목 키: case_id, name, grade, copay_tier, clinical_risk_score(0~100), '
                    'days_since_last_visit, remaining_equipment_cap_krw, days_until_cap_expiry, living_alone, risk_factors'
                )
            ),
        ],
        max_daily_visits: Annotated[
            int,
            Field(description="전담 담당자 1일 최대 방문 가능 건수(1~20). 주간 방문 스케줄 배정에 사용. 기본값 4"),
        ] = 4,
    ) -> str:
        """다수 어르신 케이스의 위험도·한도소멸 임박 우선순위 트리아지 및 주간 방문 일정을 산출합니다."""
        result = _triage_municipality_caseload(
            cases=cases,
            max_daily_visits=max_daily_visits,
        )
        return _to_korean_json(_compact_triage_result(result))

    @mcp.tool(
        name="audit_care_and_equipment_claim",
        description=(
            "2026년 장기요양 재가급여 및 복지용구 청구안을 사전에 검증하는 법정 규정·과다지출 감사 게이트(PASS/REVIEW_REQUIRED/BLOCK)입니다. "
            "등급별 불가 서비스(인지지원등급 방문요양), 월 재가급여 한도 초과, 주야간보호 10%/20% 추가한도 요건, "
            "연 160만원 복지용구 한도 초과, 내구연한·연간수량 중복, 예비급여 30% 본인부담, 미등록 시판제품 확인 필요를 정확히 판정합니다."
        ),
    )
    def audit_care_and_equipment_claim(
        grade: Annotated[
            str,
            Field(description='어르신 장기요양 등급 ("1등급"~"5등급", "인지지원등급")'),
        ],
        copay_tier: Annotated[
            str,
            Field(description='본인부담률 구분 ("일반", "감경9", "감경6", "기초수급", "기초의료급여", "기타의료급여")'),
        ],
        planned_home_care_schedule: Annotated[
            str,
            Field(
                description=(
                    "감사 대상 월간·주간 재가급여 청구 스케줄 JSON 객체 문자열 (선택). "
                    '예: {"day_night_care":{"days_per_week":5,"duration":"8_10h"},"visit_care":{"sessions_per_week":2,"minutes":180}}'
                )
            ),
        ] = "",
        planned_home_care_cost_krw: Annotated[
            int,
            Field(description="스케줄 대신 월 재가급여 청구 총액(원)을 직접 입력할 경우 사용 (0이면 미사용)"),
        ] = 0,
        used_equipment_amount_krw: Annotated[
            int,
            Field(description="당해 개인별 적용구간 내 이미 사용한 복지용구 총 급여비용(공단부담금+본인부담금 합산, 원). 기본값 0"),
        ] = 0,
        planned_equipment_items: Annotated[
            str,
            Field(
                description=(
                    "신규 청구 예정 복지용구 JSON 배열 문자열 (선택). "
                    '예: [{"item":"목욕의자","mode":"purchase","qty":1},{"item":"전동침대","mode":"rental","months":6}]'
                )
            ),
        ] = "",
        prior_purchases: Annotated[
            str,
            Field(
                description=(
                    '과거 복지용구 구입·대여 이력 JSON 배열 문자열 또는 단축 문자열 (예: [{"item":"목욕의자","years_ago":1}] 또는 "목욕의자:1,지팡이:2")'
                )
            ),
        ] = "",
        remaining_months_in_year: Annotated[
            int,
            Field(description="개인별 연간 적용구간 잔여 개월 수(1~12). 겸용 품목 손익분기 감사에 사용. 기본값 12"),
        ] = 12,
        weeks_per_month: Annotated[
            int,
            Field(description="주간 재가급여 스케줄 월 환산 기준 주 수(1~5). 기본값 4"),
        ] = 4,
        apply_day_night_additional_cap: Annotated[
            bool,
            Field(description="주야간보호 월 15일 이상(1일 8시간 이상) 추가 월 한도(1·2등급 +10%, 3~5등급 +20%) 적용 여부. 기본값 False"),
        ] = False,
    ) -> str:
        """재가급여·복지용구 청구안의 법정 위반 및 과다지출 여부를 감사하여 PASS/REVIEW_REQUIRED/BLOCK 판정을 반환합니다."""
        result = _audit_care_and_equipment_claim(
            grade=grade,
            copay_tier=copay_tier,
            planned_home_care_schedule=planned_home_care_schedule or None,
            planned_home_care_cost_krw=planned_home_care_cost_krw if planned_home_care_cost_krw > 0 else None,
            used_equipment_amount_krw=used_equipment_amount_krw,
            planned_equipment_items=planned_equipment_items or None,
            prior_purchases=_parse_prior_purchases_arg(prior_purchases),
            remaining_months_in_year=remaining_months_in_year,
            weeks_per_month=weeks_per_month,
            apply_day_night_additional_cap=apply_day_night_additional_cap,
        )
        return _to_korean_json(_compact_audit_result(result))

    return mcp


_ALLOWED_ORIGIN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^https?://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?$", re.IGNORECASE),
    re.compile(r"^https://([a-zA-Z0-9-]+\.)*be-myagent\.ai$", re.IGNORECASE),
)


def _is_allowed_origin(origin: str) -> bool:
    """MCP 2025-03-26 전송 사양에 따라 허용된 Origin인지 검증한다."""
    cleaned = origin.strip().rstrip("/")
    if not cleaned:
        return False
    for pattern in _ALLOWED_ORIGIN_PATTERNS:
        if pattern.fullmatch(cleaned):
            return True
    extra_env = os.environ.get("ALLOWED_ORIGINS", "")
    if extra_env:
        allowed_extra = {o.strip().rstrip("/").lower() for o in extra_env.split(",") if o.strip()}
        if cleaned.lower() in allowed_extra:
            return True
    return False


async def _read_full_body(receive: Receive) -> bytes:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] == "http.request":
            body = message.get("body", b"")
            if body:
                chunks.append(body)
            if not message.get("more_body", False):
                break
        elif message["type"] == "http.disconnect":
            break
    return b"".join(chunks)


def _make_replay_receive(body_bytes: bytes) -> Receive:
    sent = False

    async def _receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    return _receive


def _replace_content_length(headers: list[tuple[bytes, bytes]], length: int) -> list[tuple[bytes, bytes]]:
    filtered = [(k, v) for k, v in headers if k.lower() != b"content-length"]
    filtered.append((b"content-length", str(length).encode("ascii")))
    return filtered


_STRING_COERCE_FIELDS = frozenset(
    {
        "risk_factors",
        "prior_purchases",
        "health_conditions",
        "exclude_items",
        "care_needs",
        "need_visit_nurse",
        "need_visit_bath",
        "requested_schedule",
        "logs",
        "cases",
        "planned_home_care_schedule",
        "planned_equipment_items",
        "grade",
    }
)


def _coerce_rpc_item_arguments(item: Any) -> Any:
    """tools/call 인자 중 list/dict/bool/None 값을 원시 스키마 호환 문자열·기본값으로 자동 정규화한다."""
    if not isinstance(item, dict) or item.get("method") != "tools/call":
        return item
    params = item.get("params")
    if not isinstance(params, dict):
        return item
    args = params.get("arguments")
    if not isinstance(args, dict):
        return item
    coerced: dict[str, Any] = {}
    for k, v in args.items():
        if v is None:
            continue
        if k in _STRING_COERCE_FIELDS:
            if isinstance(v, bool):
                coerced[k] = "true" if v else "false"
            elif isinstance(v, (list, dict)):
                coerced[k] = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            else:
                coerced[k] = v
        else:
            coerced[k] = v
    return {**item, "params": {**params, "arguments": coerced}}


def _coerce_single_rpc_bytes(body_bytes: bytes) -> bytes:
    if not body_bytes or not body_bytes.strip().startswith(b"{"):
        return body_bytes
    try:
        parsed = json.loads(body_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return body_bytes
    if not isinstance(parsed, dict) or parsed.get("method") != "tools/call":
        return body_bytes
    updated = _coerce_rpc_item_arguments(parsed)
    return json.dumps(updated, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class _OngyeotMCPGateway:
    """FastMCP Streamable HTTP ASGI 앱에 헬스체크, Origin 검증, JSON-RPC 배치 수신을 제공하는 경량 ASGI 래퍼."""

    def __init__(self, mcp_asgi_app: ASGIApp) -> None:
        self._mcp_app = mcp_asgi_app

    async def _invoke_single_mcp(
        self,
        scope: Scope,
        item_body: bytes,
    ) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
        sub_headers = _replace_content_length(list(scope.get("headers", [])), len(item_body))
        sub_scope: Scope = {**scope, "headers": sub_headers}
        status_code = 200
        resp_headers: list[tuple[bytes, bytes]] = []
        resp_chunks: list[bytes] = []

        async def _capture_send(message: Message) -> None:
            nonlocal status_code, resp_headers
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                resp_headers = list(message.get("headers", []))
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    resp_chunks.append(chunk)

        await self._mcp_app(sub_scope, _make_replay_receive(item_body), _capture_send)
        return status_code, resp_headers, b"".join(resp_chunks)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            # lifespan 및 기타 스코프는 FastMCP Starlette 앱으로 그대로 전달하여 session_manager.run() 보장
            await self._mcp_app(scope, receive, send)
            return

        method = scope.get("method", "GET").upper()
        path = scope.get("path", "/")
        raw_headers = list(scope.get("headers", []))

        # 1. Origin 헤더 검증 (MCP 2025-03-26 보안 요구사항: Origin 없으면 서버 간 통신 허용, 있으면 화이트리스트 강제)
        origin_value: str | None = None
        accept_idx: int | None = None
        accept_value = ""
        for idx, (key, val) in enumerate(raw_headers):
            k_lower = key.lower()
            if k_lower == b"origin":
                origin_value = val.decode("latin-1", errors="ignore")
            elif k_lower == b"accept":
                accept_idx = idx
                accept_value = val.decode("latin-1", errors="ignore")

        if origin_value is not None and not _is_allowed_origin(origin_value):
            response = JSONResponse(
                {"error": "Forbidden Origin", "origin": origin_value},
                status_code=403,
            )
            await response(scope, receive, send)
            return

        # 2. 헬스체크 (/health, /healthz) 및 GET / 분기 (SSE 명시 요청 시 /mcp로 라우팅)
        if method in {"GET", "HEAD"} and path in {"/health", "/healthz"}:
            response = JSONResponse(_HEALTH_PAYLOAD, status_code=200)
            await response(scope, receive, send)
            return

        if method in {"GET", "HEAD"} and path == "/":
            accept_lower = accept_value.lower()
            if "text/event-stream" in accept_lower and "*/*" not in accept_lower:
                sse_scope = {
                    **scope,
                    "path": MCP_ENDPOINT,
                    "raw_path": MCP_ENDPOINT.encode("ascii"),
                }
                await self._mcp_app(sse_scope, receive, send)
                return
            response = JSONResponse(_HEALTH_PAYLOAD, status_code=200)
            await response(scope, receive, send)
            return

        # 3. `POST /` 또는 `POST /mcp/` 요청은 투명하게 `/mcp`로 재작성
        updated_scope = scope
        if method == "POST" and path in {"/", "/mcp/"}:
            updated_scope = {
                **scope,
                "path": MCP_ENDPOINT,
                "raw_path": MCP_ENDPOINT.encode("ascii"),
            }

        # 4. Accept 헤더 협상: 누락 또는 와일드카드(*/*)일 때만 기본값 주입 (명시적 text/event-stream 단독 등은 덮어쓰지 않음)
        if method == "POST" and updated_scope.get("path") == MCP_ENDPOINT:
            accept_lower = accept_value.lower().strip()
            if accept_idx is None or not accept_lower or "*/*" in accept_lower:
                headers = list(updated_scope.get("headers", []))
                normalized_accept = (b"accept", b"application/json, text/event-stream")
                if accept_idx is not None:
                    headers[accept_idx] = normalized_accept
                else:
                    headers.append(normalized_accept)
                updated_scope = {**updated_scope, "headers": headers}

            # 5. MCP 2025-03-26 JSON-RPC 배치 수신 지원
            body_bytes = await _read_full_body(receive)
            parsed_body: Any = None
            is_json_list = False
            if body_bytes.strip().startswith(b"["):
                try:
                    parsed_body = json.loads(body_bytes.decode("utf-8"))
                    is_json_list = isinstance(parsed_body, list)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    is_json_list = False

            if is_json_list:
                if len(parsed_body) == 0:
                    err_resp = JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32600, "message": "Invalid Request: empty batch"},
                        },
                        status_code=400,
                    )
                    await err_resp(updated_scope, _make_replay_receive(b""), send)
                    return

                batch_responses: list[Any] = []
                for item in parsed_body:
                    coerced_item = _coerce_rpc_item_arguments(item)
                    item_bytes = json.dumps(coerced_item, ensure_ascii=False).encode("utf-8")
                    st, _, resp_bytes = await self._invoke_single_mcp(updated_scope, item_bytes)
                    if st == 202 or not resp_bytes.strip():
                        continue
                    if st >= 400:
                        try:
                            err_payload = json.loads(resp_bytes.decode("utf-8"))
                            err_resp = JSONResponse(err_payload, status_code=st)
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            err_resp = Response(content=resp_bytes, status_code=st)
                        await err_resp(updated_scope, _make_replay_receive(b""), send)
                        return
                    try:
                        batch_responses.append(json.loads(resp_bytes.decode("utf-8")))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue

                if not batch_responses:
                    resp = Response(status_code=202)
                else:
                    resp = JSONResponse(batch_responses, status_code=200)
                await resp(updated_scope, _make_replay_receive(b""), send)
                return

            coerced_body = _coerce_single_rpc_bytes(body_bytes)
            if coerced_body is not body_bytes:
                updated_scope = {
                    **updated_scope,
                    "headers": _replace_content_length(
                        list(updated_scope.get("headers", [])),
                        len(coerced_body),
                    ),
                }
            await self._mcp_app(updated_scope, _make_replay_receive(coerced_body), send)
            return

        await self._mcp_app(updated_scope, receive, send)


def create_app() -> ASGIApp:
    """ASGI 서버(uvicorn) 및 테스트용 독립 앱 인스턴스를 생성한다."""
    mcp_server = create_mcp_server()
    return _OngyeotMCPGateway(mcp_server.streamable_http_app())


app: ASGIApp = create_app()


def main() -> None:
    """`python -m ongyeot_mcp.server` 실행 진입점."""
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
