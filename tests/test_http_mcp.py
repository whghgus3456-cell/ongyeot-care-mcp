"""온곁(Ongyeot) Stateless Streamable HTTP MCP 서버 실전 HTTP 통합 테스트."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Generator
from typing import Any

import httpx
import pytest
import uvicorn

from ongyeot_mcp.server import create_app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def live_server_url() -> Generator[str, None, None]:
    """독립 포트에서 실제 uvicorn Streamable HTTP 서버를 기동하고 종료 시 정리한다."""
    port = _find_free_port()
    config = uvicorn.Config(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10.0
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{base_url}/health", timeout=0.5)
            if resp.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        server.should_exit = True
        raise RuntimeError("테스트용 uvicorn 서버 기동 시간 초과")

    yield base_url

    server.should_exit = True
    thread.join(timeout=5.0)


def _rpc_post(
    base_url: str,
    path: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if headers is not None:
        req_headers = headers
    resp = httpx.post(f"{base_url}{path}", json=payload, headers=req_headers, timeout=10.0)
    assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text}"
    return resp.json()


def test_health_and_root_get(live_server_url: str) -> None:
    for path in ("/health", "/"):
        resp = httpx.get(f"{live_server_url}{path}", timeout=5.0)
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "status": "ok",
            "service": "ongyeot-care-mcp",
            "mcp_endpoint": "/mcp",
        }


def test_initialize_on_mcp_and_root_alias_and_proxy_host(live_server_url: str) -> None:
    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "bemyagent-probe", "version": "1.0.0"},
        },
    }

    # 1) 표준 POST /mcp
    data_mcp = _rpc_post(live_server_url, "/mcp", init_payload)
    assert data_mcp["result"]["protocolVersion"] == "2025-03-26"
    assert data_mcp["result"]["serverInfo"]["name"] == "ongyeot-care-mcp"

    # 2) POST / 투명 리라이트 별칭
    data_root = _rpc_post(live_server_url, "/", init_payload)
    assert data_root["result"]["protocolVersion"] == "2025-03-26"
    assert data_root["result"]["serverInfo"]["name"] == "ongyeot-care-mcp"

    # 3) curl 기본 Accept(*/*) 및 외부 리버스 프록시 Host 헤더 허용 검증
    data_curl_like = _rpc_post(
        live_server_url,
        "/mcp",
        init_payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "*/*",
            "Host": "ongyeot-care-mcp.kakaocloud.example.com",
        },
    )
    assert data_curl_like["result"]["serverInfo"]["name"] == "ongyeot-care-mcp"


def test_tools_list_has_five_korean_tools(live_server_url: str) -> None:
    data = _rpc_post(
        live_server_url,
        "/mcp",
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
    tools = data["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == {
        "optimize_welfare_equipment_commerce",
        "optimize_home_care_plan",
        "analyze_care_log_risk_and_trend",
        "triage_municipality_caseload",
        "audit_care_and_equipment_claim",
    }
    for tool in tools:
        desc = tool["description"]
        assert any("가" <= ch <= "힣" for ch in desc), f"{tool['name']} 설명에 한국어 누락"
        props = tool["inputSchema"]["properties"]
        assert len(props) >= 2
        for prop_name, prop_schema in props.items():
            prop_desc = prop_schema.get("description", "")
            assert any("가" <= ch <= "힣" for ch in prop_desc), (
                f"{tool['name']}.{prop_name} 파라미터 설명에 한국어 누락"
            )


def _call_tool(base_url: str, name: str, arguments: dict[str, Any], path: str = "/mcp") -> dict[str, Any]:
    """세션 헤더 없이(100% stateless) tools/call을 호출하고 JSON 결과를 파싱한다."""
    data = _rpc_post(
        base_url,
        path,
        {
            "jsonrpc": "2.0",
            "id": 100,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    result = data["result"]
    assert result.get("isError", False) is False, f"도구 오류: {result}"
    text = result["content"][0]["text"]
    return json.loads(text)


def test_stateless_tools_call_all_five_tools(live_server_url: str) -> None:
    # 1. optimize_welfare_equipment_commerce (POST / 별칭으로도 검증)
    r1 = _call_tool(
        live_server_url,
        "optimize_welfare_equipment_commerce",
        {
            "grade": "3등급",
            "copay_tier": "감경9",
            "used_equipment_amount_krw": 400_000,
            "remaining_months_in_year": 3,
            "risk_factors": ["낙상위험", "복약누락", "독거"],
            "prior_purchases": [{"item": "목욕의자", "years_ago": 1}],
            "health_conditions": ["당뇨"],
        },
        path="/",
    )
    assert r1["remaining_cap_before_krw"] == 1_200_000
    assert r1["selected_covered_total_krw"] <= 1_200_000
    assert any(b["item_id"] == "bath_chair" for b in r1["blocked_items"])

    # 2. optimize_home_care_plan
    r2 = _call_tool(
        live_server_url,
        "optimize_home_care_plan",
        {
            "grade": "4등급",
            "copay_tier": "일반",
            "care_needs": ["치매", "만성질환", "목욕불편"],
            "requested_schedule": {
                "day_night_care": {"days_per_week": 5, "duration": "8_10h"},
                "visit_care": {"sessions_per_week": 2, "minutes": 180},
            },
        },
    )
    assert r2["requested_schedule_audit"]["excess_over_cap_krw"] == 206_660
    assert r2["optimized_plan"]["overage_krw"] == 0

    # 3. analyze_care_log_risk_and_trend
    r3 = _call_tool(
        live_server_url,
        "analyze_care_log_risk_and_trend",
        {
            "senior_name": "김영숙 어르신",
            "grade": "3등급",
            "living_alone": True,
            "logs": [
                {"date": "2026-04-01", "meal_pct": 90, "med_taken": True, "sleep_hours": 7.0},
                {"date": "2026-04-02", "meal_pct": 50, "med_taken": False, "sleep_hours": 4.0, "fall_incidents": 2, "wandering_incidents": 1, "mood_score": 2, "bp_systolic": 165},
                {"date": "2026-04-03", "meal_pct": 45, "med_taken": False, "sleep_hours": 4.0, "fall_incidents": 0, "wandering_incidents": 1, "mood_score": 1.5, "bp_systolic": 160},
                {"date": "2026-04-04", "meal_pct": 40, "med_taken": False, "sleep_hours": 4.2, "fall_incidents": 0, "wandering_incidents": 0, "mood_score": 2, "bp_systolic": 158},
            ],
        },
    )
    assert r3["risk_tier"] == "긴급개입"
    assert r3["urgency_sla"] == "즉시 비상연락 및 당일 긴급 대응"

    # 4. triage_municipality_caseload
    r4 = _call_tool(
        live_server_url,
        "triage_municipality_caseload",
        {
            "cases": [
                {"case_id": "A1", "name": "김긴급", "grade": "2등급", "copay_tier": "기초수급", "clinical_risk_score": 85, "days_since_last_visit": 90, "remaining_equipment_cap_krw": 1_200_000, "days_until_cap_expiry": 20, "living_alone": True},
                {"case_id": "A2", "name": "이정기", "grade": "5등급", "copay_tier": "일반", "clinical_risk_score": 15, "days_since_last_visit": 7, "remaining_equipment_cap_krw": 300_000, "days_until_cap_expiry": 200},
            ],
            "max_daily_visits": 3,
        },
    )
    assert r4["total_cases"] == 2
    assert r4["prioritized_cases"][0]["case_id"] == "A1"

    # 5. audit_care_and_equipment_claim
    r5 = _call_tool(
        live_server_url,
        "audit_care_and_equipment_claim",
        {
            "grade": "4등급",
            "copay_tier": "일반",
            "planned_home_care_cost_krw": 1_600_000,
            "used_equipment_amount_krw": 1_500_000,
            "planned_equipment_items": [{"item": "낙상알림시스템[스마트 예비급여]", "mode": "purchase"}],
        },
    )
    assert r5["gate_status"] == "BLOCK"
    assert r5["avoided_overpayment_krw"] > 0


def test_mcp_notification_and_invalid_tool_input_handled_cleanly(live_server_url: str) -> None:
    # 1) MCP notifications/initialized -> 202 Accepted (JSON-RPC notification)
    notif_resp = httpx.post(
        f"{live_server_url}/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        timeout=5.0,
    )
    assert notif_resp.status_code == 202

    # 2) 잘못된 등급 입력 시 500 크래시 대신 MCP isError=True 한국어 오류 반환
    err_data = _rpc_post(
        live_server_url,
        "/mcp",
        {
            "jsonrpc": "2.0",
            "id": 200,
            "method": "tools/call",
            "params": {
                "name": "optimize_welfare_equipment_commerce",
                "arguments": {"grade": "9등급", "copay_tier": "일반"},
            },
        },
    )
    assert err_data["result"]["isError"] is True
    assert "지원하지 않는 장기요양 등급" in err_data["result"]["content"][0]["text"]



def test_p0_6_origin_header_validation(live_server_url: str) -> None:
    """MCP 2025-03-26 Origin 검증: Origin 없음(200), 허용 Origin(200), 비허용 Origin(403)."""
    payload = {"jsonrpc": "2.0", "id": 301, "method": "tools/list", "params": {}}

    # 1) Origin 없음 -> 200 OK (서버 간 통신)
    resp_none = httpx.post(
        f"{live_server_url}/mcp",
        json=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        timeout=5.0,
    )
    assert resp_none.status_code == 200

    # 2) 허용 Origin (localhost 및 *.be-myagent.ai) -> 200 OK
    for allowed_origin in ("http://localhost:3000", "http://127.0.0.1:8080", "https://builder.be-myagent.ai"):
        resp_ok = httpx.post(
            f"{live_server_url}/mcp",
            json=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Origin": allowed_origin,
            },
            timeout=5.0,
        )
        assert resp_ok.status_code == 200, f"허용 Origin 거부됨: {allowed_origin}"

    # 3) 악성/미허용 Origin -> 403 Forbidden
    resp_evil = httpx.post(
        f"{live_server_url}/mcp",
        json=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Origin": "https://evil.example",
        },
        timeout=5.0,
    )
    assert resp_evil.status_code == 403
    assert resp_evil.json()["error"] == "Forbidden Origin"


def test_p0_7_jsonrpc_batch_and_http_negotiation(live_server_url: str) -> None:
    """MCP 2025-03-26 JSON-RPC 배치 수신(혼합/알림전용/빈배치) 및 Accept 협상·GET / SSE 분기 검증."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    # 1) 혼합 배치: initialize + tools/list + notification -> 응답 2건 JSON 배열
    batch_payload = [
        {
            "jsonrpc": "2.0",
            "id": "b-1",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "batch-test", "version": "1.0.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": "b-2", "method": "tools/list", "params": {}},
    ]
    batch_resp = httpx.post(f"{live_server_url}/mcp", json=batch_payload, headers=headers, timeout=10.0)
    assert batch_resp.status_code == 200
    batch_data = batch_resp.json()
    assert isinstance(batch_data, list)
    assert len(batch_data) == 2
    assert {item["id"] for item in batch_data} == {"b-1", "b-2"}

    # 2) 알림 전용 배치 -> 202 Accepted
    notif_batch_resp = httpx.post(
        f"{live_server_url}/mcp",
        json=[{"jsonrpc": "2.0", "method": "notifications/initialized"}],
        headers=headers,
        timeout=5.0,
    )
    assert notif_batch_resp.status_code == 202

    # 3) 빈 배치 -> 400 Invalid Request
    empty_batch_resp = httpx.post(f"{live_server_url}/mcp", json=[], headers=headers, timeout=5.0)
    assert empty_batch_resp.status_code == 400

    # 4) 명시적 Accept: text/event-stream 단독 POST는 덮어쓰지 않고 406 반환
    sse_only_post = httpx.post(
        f"{live_server_url}/mcp",
        json={"jsonrpc": "2.0", "id": 401, "method": "tools/list", "params": {}},
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        timeout=5.0,
    )
    assert sse_only_post.status_code == 406

    # 5) GET / with Accept: text/event-stream -> /mcp SSE 스트림으로 라우팅 (헬스 JSON 미반환)
    with httpx.stream(
        "GET",
        f"{live_server_url}/",
        headers={"Accept": "text/event-stream"},
        timeout=5.0,
    ) as get_root_sse:
        assert get_root_sse.status_code == 200
        assert "text/event-stream" in get_root_sse.headers.get("content-type", "")

    # 6) 무상태 서버 DELETE /mcp -> 405
    del_mcp = httpx.delete(f"{live_server_url}/mcp", timeout=5.0)
    assert del_mcp.status_code == 405


def test_p2_tool_descriptions_have_no_single_quoted_json(live_server_url: str) -> None:
    """도구 파라미터 설명에 작은따옴표 의사 JSON 예시가 없는지 검증."""
    data = _rpc_post(
        live_server_url,
        "/mcp",
        {"jsonrpc": "2.0", "id": 501, "method": "tools/list", "params": {}},
    )
    for tool in data["result"]["tools"]:
        for prop_name, prop_schema in tool["inputSchema"]["properties"].items():
            desc = prop_schema.get("description", "")
            assert "{'" not in desc and "[{'item'" not in desc, (
                f"{tool['name']}.{prop_name} 설명에 작은따옴표 의사 JSON이 남아 있음: {desc}"
            )


def test_p2_primitive_schemas_and_compact_payloads_for_builder(live_server_url: str) -> None:
    """BeMyAgent Builder/Langflow 호환: 원시 파라미터 스키마(anyOf/object/array 0건) 및 응답 크기 <= 2800자 검증."""
    data = _rpc_post(
        live_server_url,
        "/mcp",
        {"jsonrpc": "2.0", "id": 601, "method": "tools/list", "params": {}},
    )
    for tool in data["result"]["tools"]:
        for prop_name, prop_schema in tool["inputSchema"]["properties"].items():
            assert "anyOf" not in prop_schema, f"{tool['name']}.{prop_name}에 anyOf 존재"
            assert prop_schema.get("type") in {"string", "integer", "boolean"}, (
                f"{tool['name']}.{prop_name} 비원시 타입: {prop_schema}"
            )

    # 시나리오 1 단축 문자열 prior_purchases + JSON 문자열 requested_schedule 검증
    sched_str = json.dumps(
        {
            "day_night_care": {"days_per_week": 5, "duration": "8_10h"},
            "visit_care": {"sessions_per_week": 2, "minutes": 180},
            "visit_bath": {"sessions_per_month": 4, "bath_type": "차량내"},
            "visit_nurse": {"sessions_per_month": 4, "duration": "60분미만"},
        },
        ensure_ascii=False,
    )
    r1 = _call_tool(
        live_server_url,
        "optimize_welfare_equipment_commerce",
        {
            "grade": "3등급",
            "copay_tier": "감경9",
            "used_equipment_amount_krw": 170_000,
            "remaining_months_in_year": 8,
            "risk_factors": "낙상위험,복약누락,치매,독거",
            "prior_purchases": "목욕의자:1,지팡이:2",
            "health_conditions": "당뇨",
        },
    )
    assert r1["selected_covered_total_krw"] == 1_389_100
    assert r1["senior_copay_krw"] == 148_410
    assert r1["total_commerce_conversion_krw"] == 1_880_100
    assert any(b["item_id"] == "bath_chair" for b in r1["blocked_items"])
    assert any(r["item_id"] == "walking_cane" for r in r1["re_eligible_items"])
    assert len(json.dumps(r1, ensure_ascii=False, separators=(",", ":"))) <= 2800

    r2 = _call_tool(
        live_server_url,
        "optimize_home_care_plan",
        {
            "grade": "3등급",
            "copay_tier": "감경9",
            "care_needs": "치매,당뇨,독거",
            "need_visit_nurse": "true",
            "need_visit_bath": "true",
            "requested_schedule": sched_str,
        },
    )
    assert r2["requested_schedule_audit"]["excess_over_cap_krw"] == 691_800
    assert len(json.dumps(r2, ensure_ascii=False, separators=(",", ":"))) <= 2800

    r3 = _call_tool(
        live_server_url,
        "audit_care_and_equipment_claim",
        {
            "grade": "3등급",
            "copay_tier": "감경9",
            "planned_home_care_schedule": sched_str,
            "used_equipment_amount_krw": 170_000,
            "planned_equipment_items": json.dumps([{"item": "목욕의자", "mode": "purchase", "qty": 1}], ensure_ascii=False),
            "prior_purchases": "목욕의자:1,지팡이:2",
            "remaining_months_in_year": 8,
        },
    )
    assert r3["gate_status"] == "BLOCK"
    assert r3["avoided_overpayment_krw"] == 849_800
    assert len(json.dumps(r3, ensure_ascii=False, separators=(",", ":"))) <= 2800
