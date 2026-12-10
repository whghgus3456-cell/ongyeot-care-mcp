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
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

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
    return json.dumps(data, ensure_ascii=False, indent=2)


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
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @mcp.tool(
        name="optimize_welfare_equipment_commerce",
        description=(
            "2026년 장기요양 복지용구 연간 160만원 공단 급여 한도 내에서 내구연한·연간수량 중복을 차단하고, "
            "겸용 품목의 구입·대여 손익분기를 비교해 임상 위험 커버 효용을 극대화하는 최적 복지용구 조합을 계산합니다. "
            "당뇨·연하곤란·낙상 등 비급여 민간 실버 커머스 상품은 공단 한도와 엄격히 분리하여 별도 추천합니다."
        ),
    )
    def optimize_welfare_equipment_commerce(
        grade: Annotated[
            str,
            Field(description="어르신 장기요양 등급 (예: '1등급', '2등급', '3등급', '4등급', '5등급', '인지지원등급')"),
        ],
        copay_tier: Annotated[
            str,
            Field(description="본인부담률 구분 ('일반'[15%], '감경9'[9%], '감경6'[6%], '기초수급'[0%], '의료급여'[0%])"),
        ],
        used_equipment_amount_krw: Annotated[
            int,
            Field(description="당해 적용구간 내 이미 사용한 복지용구 공단 급여액(원). 기본값 0"),
        ] = 0,
        remaining_months_in_year: Annotated[
            int,
            Field(description="복지용구 연간 적용구간 잔여 개월 수(1~12). 겸용 품목 구입 vs 대여 손익분기 계산에 사용. 기본값 12"),
        ] = 12,
        risk_factors: Annotated[
            list[str] | str | None,
            Field(description="어르신 임상·생활 위험 요인 목록 또는 쉼표 구분 문자열 (예: ['낙상위험', '복약누락', '독거', '배회', '욕창위험'])"),
        ] = None,
        prior_purchases: Annotated[
            list[dict[str, Any]] | str | None,
            Field(
                description=(
                    "과거 복지용구 구입·대여 이력 목록 또는 JSON 배열 문자열. "
                    "예: [{'item': '목욕의자', 'years_ago': 1}, {'item': '지팡이', 'years_ago': 2}]. "
                    "내구연한 중복 차단 및 만료 재구입 가능 여부를 자동 판정합니다."
                )
            ),
        ] = None,
        smart_priority: Annotated[
            bool,
            Field(description="스마트 복지용구 및 예비급여 기기(낙상알림시스템, 디지털 복약알림기, GPS 배회감지기 등) 우선 추천 가중치 부여 여부. 기본값 True"),
        ] = True,
        copay_budget_krw: Annotated[
            int | None,
            Field(description="보호자·어르신이 감당 가능한 최대 본인부담금 예산 상한(원). 미지정 시 한도 내 최적화"),
        ] = None,
        include_silver_commerce: Annotated[
            bool,
            Field(description="비급여 민간 실버 커머스(당뇨·저염 케어식단, 고관절 팬츠 등)를 공단 한도와 분리해 함께 추천할지 여부. 기본값 True"),
        ] = True,
        health_conditions: Annotated[
            list[str] | str | None,
            Field(description="만성질환·건강상태 목록 또는 쉼표 구분 문자열 (예: ['당뇨', '고혈압', '연하곤란', '영양저하'])"),
        ] = None,
        exclude_items: Annotated[
            list[str] | str | None,
            Field(description="추천에서 제외할 복지용구 품목명 또는 ID 목록"),
        ] = None,
    ) -> str:
        """2026년 복지용구 연간 160만원 한도 및 비급여 실버 커머스 최적 조합을 산출합니다."""
        result = _optimize_welfare_equipment_commerce(
            grade=grade,
            copay_tier=copay_tier,
            used_equipment_amount_krw=used_equipment_amount_krw,
            remaining_months_in_year=remaining_months_in_year,
            risk_factors=risk_factors,
            prior_purchases=prior_purchases,
            smart_priority=smart_priority,
            copay_budget_krw=copay_budget_krw,
            include_silver_commerce=include_silver_commerce,
            health_conditions=health_conditions,
            exclude_items=exclude_items,
        )
        return _to_korean_json(result)

    @mcp.tool(
        name="optimize_home_care_plan",
        description=(
            "2026년 장기요양 등급별 월 재가급여 한도와 법정 수가표(주야간보호·방문요양·방문간호·방문목욕)를 기반으로 "
            "한도 초과 0원(100% 본인부담 페널티 차단) 최적 월간 케어플랜을 설계합니다. "
            "기존 요청 스케줄이 있으면 초과 페널티를 정확히 진단·절감액을 계산하고, "
            "2026년 돌봄통합지원법 4대 분야 지자체 연계 서비스와 바우처 차감까지 함께 제시합니다."
        ),
    )
    def optimize_home_care_plan(
        grade: Annotated[
            str,
            Field(description="어르신 장기요양 등급 ('1등급', '2등급', '3등급', '4등급', '5등급', '인지지원등급')"),
        ],
        copay_tier: Annotated[
            str,
            Field(description="본인부담률 구분 ('일반'[15%], '감경9'[9%], '감경6'[6%], '기초수급'[0%], '의료급여'[0%])"),
        ],
        care_needs: Annotated[
            list[str] | str | None,
            Field(description="돌봄 필요 요인 목록 또는 쉼표 구분 문자열 (예: ['치매', '만성질환', '목욕불편', '독거', '와상'])"),
        ] = None,
        prefer_day_night_care: Annotated[
            bool,
            Field(description="주야간보호(데이케어) 우선 편성 여부. 와상·보행불가 시 자동으로 방문 중심 편성. 기본값 True"),
        ] = True,
        need_visit_nurse: Annotated[
            bool | None,
            Field(description="방문간호 포함 여부. 미지정 시 만성질환·당뇨·고혈압·욕창·복약누락 태그에 따라 자동 판단"),
        ] = None,
        need_visit_bath: Annotated[
            bool | None,
            Field(description="방문목욕 포함 여부. 미지정 시 목욕불편·와상·거동불편 태그에 따라 자동 판단"),
        ] = None,
        requested_schedule: Annotated[
            dict[str, Any] | str | None,
            Field(
                description=(
                    "사전 점검할 희망 주간·월간 스케줄 JSON 객체 또는 문자열. "
                    "예: {'day_night_care': {'days_per_week': 5, 'duration': '8_10h'}, "
                    "'visit_care': {'sessions_per_week': 5, 'minutes': 180}, "
                    "'visit_bath': {'sessions_per_month': 4, 'bath_type': '차량내'}, "
                    "'visit_nurse': {'sessions_per_month': 4, 'duration': '60분미만'}}"
                )
            ),
        ] = None,
        local_voucher_krw: Annotated[
            int,
            Field(description="지자체 돌봄 바우처 추가 지원액(원). 본인부담금에서 추가 차감. 기본값 0"),
        ] = 0,
        weeks_per_month: Annotated[
            int,
            Field(description="주간 스케줄 월 환산 기준 주 수(1~5). 기본값 4"),
        ] = 4,
    ) -> str:
        """2026년 재가급여 월 한도 내 최적 케어플랜 및 돌봄통합지원 연계안을 산출합니다."""
        result = _optimize_home_care_plan(
            grade=grade,
            copay_tier=copay_tier,
            care_needs=care_needs,
            prefer_day_night_care=prefer_day_night_care,
            need_visit_nurse=need_visit_nurse,
            need_visit_bath=need_visit_bath,
            requested_schedule=requested_schedule,
            local_voucher_krw=local_voucher_krw,
            weeks_per_month=weeks_per_month,
        )
        return _to_korean_json(result)

    @mcp.tool(
        name="analyze_care_log_risk_and_trend",
        description=(
            "요양보호사가 기록한 일일 케어로그 시계열(식사율·복약·수면·낙상·배회·정서·혈압)을 결정론적으로 분석하여 "
            "전반기 대비 후반기 악화 추이, 연속 복약 누락일, 가중 위험점수(0~100), 위험등급(정상/주의/경고/긴급개입), "
            "대응 SLA(48시간 내 대면 방문 등), 후속 스마트 복지용구 추천, "
            "보호자 알림장 데이터 및 지자체 통합돌봄 3개월 모니터링 보고서 데이터를 동시에 생성합니다."
        ),
    )
    def analyze_care_log_risk_and_trend(
        logs: Annotated[
            list[dict[str, Any]] | str,
            Field(
                description=(
                    "일일 케어로그 배열 또는 JSON 배열 문자열. "
                    "각 항목 키: date(YYYY-MM-DD), meal_pct(0~100), med_taken(bool), sleep_hours(float), "
                    "fall_incidents(int), wandering_incidents(int), mood_score(1~5), bp_systolic(int|null), notes(str)"
                )
            ),
        ],
        senior_name: Annotated[
            str,
            Field(description="어르신 성함 또는 호칭 (예: '김영숙 어르신'). 기본값 '어르신'"),
        ] = "어르신",
        grade: Annotated[
            str | None,
            Field(description="어르신 장기요양 등급 (선택 입력, 예: '3등급')"),
        ] = None,
        living_alone: Annotated[
            bool,
            Field(description="독거 어르신 여부. 위험 징후 존재 시 응급 취약 가산 점수 적용. 기본값 False"),
        ] = False,
    ) -> str:
        """케어로그 시계열 위험 분석·보호자 알림장·지자체 모니터링 보고서 데이터를 산출합니다."""
        result = _analyze_care_log_risk_and_trend(
            logs=logs,
            senior_name=senior_name,
            grade=grade,
            living_alone=living_alone,
        )
        return _to_korean_json(result)

    @mcp.tool(
        name="triage_municipality_caseload",
        description=(
            "지자체 통합돌봄 전담부서 또는 재가센터가 관리하는 다수 어르신(2~100명)의 데이터를 일괄 분석하여 "
            "임상 위험도, 방문 공백(3개월 모니터링 기준), 복지용구 연 160만원 한도 소멸 임박도를 종합 점수화합니다. "
            "긴급개입(48시간내)·우선방문(금주내)·한도소멸임박_매칭대상(30일내)·정기관리 4단계 분류, "
            "소멸 위기 급여액·커머스 전환 매출 기회·주간 방문 스케줄을 일괄 산출합니다."
        ),
    )
    def triage_municipality_caseload(
        cases: Annotated[
            list[dict[str, Any]] | str,
            Field(
                description=(
                    "어르신 사례 배열(최대 100명) 또는 JSON 배열 문자열. "
                    "각 항목 키: case_id, name(또는 senior_name), grade, copay_tier, clinical_risk_score(0~100), "
                    "days_since_last_visit, remaining_equipment_cap_krw(또는 used_equipment_amount_krw), "
                    "days_until_cap_expiry, living_alone, risk_factors, district"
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
        return _to_korean_json(result)

    @mcp.tool(
        name="audit_care_and_equipment_claim",
        description=(
            "2026년 장기요양 재가급여 및 복지용구 청구안을 사전에 검증하는 법정 규정·과다지출 감사 게이트(PASS/BLOCK)입니다. "
            "월 재가급여 한도 초과(100% 자부담 페널티), 연 160만원 복지용구 한도 초과, 내구연한 중복 급여, "
            "연간 수량 한도 초과, 구입·대여 품목 구분 오류, 겸용 품목 비최적 방식 선택을 정확히 적발하고 예방 절감액을 산출합니다."
        ),
    )
    def audit_care_and_equipment_claim(
        grade: Annotated[
            str,
            Field(description="어르신 장기요양 등급 ('1등급'~'5등급', '인지지원등급')"),
        ],
        copay_tier: Annotated[
            str,
            Field(description="본인부담률 구분 ('일반', '감경9', '감경6', '기초수급', '의료급여')"),
        ],
        planned_home_care_schedule: Annotated[
            dict[str, Any] | str | None,
            Field(description="감사 대상 월간·주간 재가급여 청구 스케줄 JSON 객체 또는 문자열 (선택)"),
        ] = None,
        planned_home_care_cost_krw: Annotated[
            int | None,
            Field(description="스케줄 대신 월 재가급여 청구 총액(원)을 직접 입력할 경우 사용 (선택)"),
        ] = None,
        used_equipment_amount_krw: Annotated[
            int,
            Field(description="당해 연도 이미 사용한 복지용구 공단 급여액(원). 기본값 0"),
        ] = 0,
        planned_equipment_items: Annotated[
            list[dict[str, Any]] | str | None,
            Field(
                description=(
                    "신규 청구 예정 복지용구 목록 또는 JSON 배열 문자열. "
                    "예: [{'item': '목욕의자', 'mode': 'purchase', 'qty': 1}, "
                    "{'item': '전동침대', 'mode': 'rental', 'months': 6}]"
                )
            ),
        ] = None,
        prior_purchases: Annotated[
            list[dict[str, Any]] | str | None,
            Field(description="과거 복지용구 구입·대여 이력 목록 또는 JSON 배열 문자열 (내구연한·연간수량 중복 검증용)"),
        ] = None,
        remaining_months_in_year: Annotated[
            int,
            Field(description="연간 적용구간 잔여 개월 수(1~12). 겸용 품목 손익분기 감사에 사용. 기본값 12"),
        ] = 12,
        weeks_per_month: Annotated[
            int,
            Field(description="주간 재가급여 스케줄 월 환산 기준 주 수(1~5). 기본값 4"),
        ] = 4,
    ) -> str:
        """재가급여·복지용구 청구안의 법정 위반 및 과다지출 여부를 감사하여 PASS/BLOCK 판정을 반환합니다."""
        result = _audit_care_and_equipment_claim(
            grade=grade,
            copay_tier=copay_tier,
            planned_home_care_schedule=planned_home_care_schedule,
            planned_home_care_cost_krw=planned_home_care_cost_krw,
            used_equipment_amount_krw=used_equipment_amount_krw,
            planned_equipment_items=planned_equipment_items,
            prior_purchases=prior_purchases,
            remaining_months_in_year=remaining_months_in_year,
            weeks_per_month=weeks_per_month,
        )
        return _to_korean_json(result)

    return mcp


class _OngyeotMCPGateway:
    """FastMCP Streamable HTTP ASGI 앱에 헬스체크 및 `POST /` 별칭을 제공하는 경량 ASGI 래퍼."""

    def __init__(self, mcp_asgi_app: ASGIApp) -> None:
        self._mcp_app = mcp_asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            # lifespan 및 기타 스코프는 FastMCP Starlette 앱으로 그대로 전달하여 session_manager.run() 보장
            await self._mcp_app(scope, receive, send)
            return

        method = scope.get("method", "GET").upper()
        path = scope.get("path", "/")

        if method in {"GET", "HEAD"} and path in {"/", "/health", "/healthz"}:
            response = JSONResponse(_HEALTH_PAYLOAD, status_code=200)
            await response(scope, receive, send)
            return

        # `POST /` 또는 `POST /mcp/` 요청은 투명하게 `/mcp`로 재작성
        updated_scope = scope
        if method == "POST" and path in {"/", "/mcp/"}:
            updated_scope = {
                **scope,
                "path": MCP_ENDPOINT,
                "raw_path": MCP_ENDPOINT.encode("ascii"),
            }

        # curl 등 간이 클라이언트가 Accept 헤더를 누락하거나 단일 MIME만 보낼 때 406 방지
        if method == "POST" and updated_scope.get("path") == MCP_ENDPOINT:
            headers = list(updated_scope.get("headers", []))
            accept_idx: int | None = None
            has_both_accept = False
            for idx, (key, val) in enumerate(headers):
                if key.lower() == b"accept":
                    accept_idx = idx
                    val_lower = val.lower()
                    if b"application/json" in val_lower and b"text/event-stream" in val_lower:
                        has_both_accept = True
                    break
            if not has_both_accept:
                normalized_accept = (b"accept", b"application/json, text/event-stream")
                if accept_idx is not None:
                    headers[accept_idx] = normalized_accept
                else:
                    headers.append(normalized_accept)
                updated_scope = {**updated_scope, "headers": headers}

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
