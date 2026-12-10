# ongyeot-care-mcp

**온곁 (2026 돌봄통합지원 × 실버·복지용구 커머스 통합 케어 OS)** 전용 무상태(Stateless) Streamable HTTP MCP 서버입니다.

2026년 보건복지부·국민건강보험공단 장기요양보험 법정 수가표, 등급별 월 재가급여 한도, 연간 160만원 복지용구 한도, 내구연한·연간수량 제한 규정 및 2026.3.27 시행 돌봄통합지원법 4대 분야 연계 기준을 외부 네트워크 호출 없는 100% 결정론적 Python 엔진으로 제공합니다.

## 핵심 특징

- **Zero External Network & 100% Stateless**: 외부 API 호출 및 요청 간 파일 저장이 전혀 없는 순수 결정론적 연산 서버
- **MCP 2025-03-26 Streamable HTTP**: 공식 `mcp` SDK (`FastMCP(..., stateless_http=True, json_response=True)`) 기반, 포트 `8000`
- **경로 호환성 보장**:
  - `POST /mcp`: 표준 MCP Streamable HTTP 엔드포인트
  - `POST /`: 내부적으로 `/mcp`로 투명 재작성 (클라이언트·플랫폼 경로 차이 방지)
  - `GET /health`, `GET /`: `200 OK` JSON 헬스체크

## 제공 MCP 도구 (5종)

| 도구명 | 기능 요약 |
| --- | --- |
| `optimize_welfare_equipment_commerce` | 2026년 연 160만원 복지용구 한도 내 내구연한 중복 차단, 겸용 품목 구입·대여 손익분기 비교, 0/1 정확 조합 최적화 및 비급여 민간 실버 커머스 분리 매칭 |
| `optimize_home_care_plan` | 2026년 등급별 월 재가급여 한도(1등급~인지지원등급) 초과 0원 최적 스케줄 설계, 초과 시 100% 본인부담 페널티 진단·절감 및 돌봄통합지원 4대 분야 연계 |
| `analyze_care_log_risk_and_trend` | 요양보호사 일일 케어로그 시계열 위험 분석(0~100점, 정상/주의/경고/긴급개입, SLA), 후속 스마트 복지용구 추천, 보호자 알림장·지자체 3개월 모니터링 데이터 생성 |
| `triage_municipality_caseload` | 지자체·재가센터 다수 어르신(최대 100명) 위험도·방문공백·한도소멸 임박 일괄 트리아지, 커머스 전환 매출 기회 및 주간 방문 스케줄 산출 |
| `audit_care_and_equipment_claim` | 월 재가급여 한도·연 160만원 복지용구 한도·내구연한 중복·연간수량·구입/대여 오류·겸용 비최적 선택 사전 차단 감사 게이트 (`PASS`/`BLOCK`) |

## 로컬 실행

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/uvicorn ongyeot_mcp.server:app --host 0.0.0.0 --port 8000
```

## Docker 실행

```bash
docker build -t ongyeot-care-mcp .
docker run --rm -p 8000:8000 ongyeot-care-mcp
```

## Stateless Streamable HTTP 검증 예시

```bash
# 1. 헬스체크
curl -s http://127.0.0.1:8000/health

# 2. MCP initialize (2025-03-26)
curl -s -X POST http://127.0.0.1:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"probe","version":"1.0"}}}'

# 3. 도구 목록 조회 (tools/list)
curl -s -X POST http://127.0.0.1:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'

# 4. 도구 호출 (tools/call, 세션 헤더 불필요)
curl -s -X POST http://127.0.0.1:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"optimize_welfare_equipment_commerce","arguments":{"grade":"3등급","copay_tier":"감경9","used_equipment_amount_krw":400000,"remaining_months_in_year":3,"risk_factors":["낙상위험","복약누락","독거"]}}}'
```

## 테스트 실행

```bash
.venv/bin/pytest -v
```
