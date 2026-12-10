"""온곁(Ongyeot) 핵심 비즈니스 로직 — 5대 결정론적 최적화·위험분석·감사 엔진.

원칙:
- 외부 네트워크 호출 및 파일 영속화 0건 (100% 순수 파이썬, stateless).
- 웹/MCP 프레임워크 의존성 0건 (순수 도메인 로직 분리).
- 모든 금액 계산은 원(KRW) 정수 단위로 수행해 부동소수점 오차를 제거한다.
"""

from __future__ import annotations

import json
import math
from datetime import date
from typing import Any

from ongyeot_mcp.catalog_2026 import (
    ANNUAL_EQUIPMENT_CAP_KRW,
    COPAY_RATES,
    DAY_NIGHT_CARE_FEES_2026,
    DAY_NIGHT_DURATION_HOURS,
    EQUIPMENT_BY_ID,
    EQUIPMENT_CATALOG_2026,
    GRADE_ADDITIONAL_CAP_RATE_2026,
    GRADE_ALLOWED_HOME_CARE_SERVICES_2026,
    GRADE_MONTHLY_CAP_2026,
    INTEGRATED_CARE_LOCAL_SERVICES_2026,
    PILOT_BENEFIT_GENERAL_COPAY_RATE,
    PILOT_BENEFIT_REGION_NOTICE,
    SILVER_COMMERCE_CATALOG_2026,
    VISIT_BATH_FEES_2026,
    VISIT_CARE_FEES_2026,
    VISIT_NURSE_DURATION_HOURS,
    VISIT_NURSE_FEES_2026,
    WelfareEquipmentItem,
    find_equipment_item,
    normalize_copay_tier,
    normalize_grade,
)

# ---------------------------------------------------------------------------
# 공통 경계 정규화·산술 유틸리티
# ---------------------------------------------------------------------------

_TAG_SYNONYMS: dict[str, tuple[str, ...]] = {
    "낙상": ("낙상위험", "보행불안"),
    "낙상위험": ("낙상위험",),
    "미끄러짐": ("미끄럼위험", "낙상위험"),
    "욕실": ("욕실위험", "낙상위험"),
    "화장실": ("화장실낙상", "욕실위험", "야간배뇨"),
    "문턱": ("문턱낙상", "낙상위험"),
    "보행": ("보행불안", "거동불편"),
    "거동불편": ("거동불편", "보행불안"),
    "와상": ("와상", "욕창위험", "체위변경"),
    "욕창": ("욕창위험", "체위변경"),
    "복약": ("복약누락", "만성질환"),
    "복약누락": ("복약누락",),
    "투약누락": ("복약누락",),
    "치매": ("치매", "인지저하"),
    "인지저하": ("인지저하", "치매"),
    "배회": ("배회", "실종위험", "치매"),
    "실종": ("실종위험", "배회"),
    "독거": ("독거", "고립", "응급대응"),
    "우울": ("우울", "고립", "정서지원"),
    "고립": ("고립", "독거", "정서지원"),
    "당뇨": ("당뇨", "만성질환"),
    "고혈압": ("고혈압", "만성질환"),
    "혈압": ("고혈압", "만성질환"),
    "연하곤란": ("연하곤란", "식사저하"),
    "삼킴곤란": ("연하곤란", "식사저하"),
    "식사저하": ("식사저하", "영양저하"),
    "영양저하": ("영양저하", "식사저하"),
    "요실금": ("요실금", "배설불편"),
    "야간배뇨": ("야간배뇨", "화장실낙상"),
    "목욕": ("목욕불편", "욕실위험"),
    "구강": ("구강위생",),
    "휠체어": ("휠체어사용", "거동불편"),
    "퇴원": ("퇴원직후",),
}

# 상호 중복 추천을 방지하는 동일 기능군 (예: 배회감지기 태그형 vs GPS형)
_MUTUALLY_EXCLUSIVE_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"wandering_detector_tag", "wandering_detector_gps"}),
)


# Knowledge 05 표준 위험등급별 대응 SLA
_KNOWLEDGE_05_SLA: dict[str, str] = {
    "정상": "정기 3개월 모니터링",
    "주의": "7일 이내 전화·현장 점검",
    "경고": "48시간 이내 대면 방문 점검",
    "긴급개입": "즉시 비상연락 및 당일 긴급 대응",
}


def _calc_subsidy_and_copay(amount_krw: int, copay_rate: float) -> tuple[int, int]:
    """청구명세서 단위 10원 미만 절사 기준으로 (공단부담금, 본인부담금)을 정확히 분할한다."""
    if amount_krw <= 0:
        return 0, 0
    rate_bps = int(round(copay_rate * 10_000))
    copay_krw = ((amount_krw * rate_bps) // 100_000) * 10
    subsidy_krw = amount_krw - copay_krw
    return subsidy_krw, copay_krw


def _effective_item_copay_rate(item: WelfareEquipmentItem, base_copay_rate: float) -> float:
    """일반 복지용구와 예비급여 시범사업 품목(일반 30%)의 적용 본인부담률을 산출한다."""
    if not item.is_pilot_benefit:
        return base_copay_rate
    if base_copay_rate <= 0.0:
        return 0.0
    if abs(base_copay_rate - 0.15) < 1e-9:
        return PILOT_BENEFIT_GENERAL_COPAY_RATE
    return round(base_copay_rate * 2.0, 4)


def _parse_bool(value: Any, field_name: str, *, allow_none: bool = False) -> bool | None:
    """문자열 'false'/'0'/'no'/'아니오' 등을 안전하게 불리언으로 변환한다."""
    if value is None:
        if allow_none:
            return None
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value in (0, 1):
            return bool(value)
        raise ValueError(f"{field_name}는 불리언 값이어야 합니다: {value}")
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned == "" and allow_none:
            return None
        if cleaned in {"true", "1", "y", "yes", "복용", "완료", "예", "네"}:
            return True
        if cleaned in {"false", "0", "n", "no", "미복용", "아니오", "아니요"}:
            return False
        raise ValueError(f"{field_name} 불리언 파싱 실패: '{value}'")
    raise ValueError(f"{field_name}는 불리언 값이어야 합니다: {value!r}")


def _parse_string_list(value: list[str] | tuple[str, ...] | str | None, field_name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{field_name} JSON 배열 파싱 실패: {exc}") from exc
            if not isinstance(parsed, list):
                raise ValueError(f"{field_name}는 문자열 목록이어야 합니다.")
            return [str(v).strip() for v in parsed if str(v).strip()]
        return [part.strip() for part in stripped.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    raise ValueError(f"{field_name}는 문자열 목록 또는 JSON 배열이어야 합니다.")


def _parse_object_list(
    value: list[dict[str, Any]] | str | None,
    field_name: str,
) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field_name} JSON 파싱 실패: {exc}") from exc
        if not isinstance(parsed, list):
            raise ValueError(f"{field_name}는 객체 배열(list[dict])이어야 합니다.")
        value = parsed
    if not isinstance(value, list):
        raise ValueError(f"{field_name}는 객체 배열(list[dict])이어야 합니다.")
    result: list[dict[str, Any]] = []
    for idx, entry in enumerate(value):
        if not isinstance(entry, dict):
            raise ValueError(f"{field_name}[{idx}]는 JSON 객체(dict)여야 합니다.")
        result.append(entry)
    return result


def _parse_dict(value: dict[str, Any] | str | None, field_name: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field_name} JSON 파싱 실패: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"{field_name}는 JSON 객체(dict)여야 합니다.")
        return parsed
    if isinstance(value, dict):
        return value
    raise ValueError(f"{field_name}는 JSON 객체(dict)여야 합니다.")


def _expand_tags(raw_tags: list[str]) -> set[str]:
    expanded: set[str] = set()
    for raw in raw_tags:
        cleaned = raw.strip().replace(" ", "")
        if not cleaned:
            continue
        expanded.add(cleaned)
        for keyword, synonyms in _TAG_SYNONYMS.items():
            if keyword == cleaned or keyword in cleaned:
                expanded.update(synonyms)
    return expanded


def _format_years(val: float) -> str:
    if float(val).is_integer():
        return str(int(val))
    return f"{val:.1f}"


def _extract_prior_usage(
    prior_purchases: list[dict[str, Any]],
) -> tuple[
    dict[str, list[dict[str, Any]]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """기구입·대여 이력을 분석하여 (품목별 이력, 차단 품목, 내구연한 만료 재구입 가능 품목)을 산출한다."""
    by_item_id: dict[str, list[dict[str, Any]]] = {}
    for entry in prior_purchases:
        raw_ref = (
            entry.get("item_id")
            or entry.get("item")
            or entry.get("name_ko")
            or entry.get("name")
            or ""
        )
        matched = find_equipment_item(str(raw_ref))
        if matched is None:
            continue
        years_ago = float(entry.get("years_ago", 0))
        if years_ago < 0:
            raise ValueError(f"기구입 경과 연수(years_ago)는 0 이상이어야 합니다: {raw_ref}")
        qty = int(entry.get("qty", entry.get("quantity", 1)))
        if qty < 1:
            qty = 1
        qty_this_year = entry.get("qty_this_year", entry.get("purchased_this_year_qty"))
        if qty_this_year is None:
            qty_this_year_int = qty if years_ago < 1.0 else 0
        else:
            qty_this_year_int = int(qty_this_year)
        by_item_id.setdefault(matched.item_id, []).append(
            {
                "item": matched,
                "years_ago": years_ago,
                "qty": qty,
                "qty_this_year": qty_this_year_int,
                "mode": str(entry.get("mode", "purchase")),
            }
        )

    blocked_items: list[dict[str, Any]] = []
    re_eligible_items: list[dict[str, Any]] = []

    for item_id, records in by_item_id.items():
        item = EQUIPMENT_BY_ID[item_id]
        if item.durable_years is not None:
            active_records = [r for r in records if r["years_ago"] < item.durable_years]
            expired_records = [r for r in records if r["years_ago"] >= item.durable_years]
            active_qty = sum(r["qty"] for r in active_records)
            if active_qty >= item.annual_qty_limit:
                # 가장 최근(잔여기간이 가장 긴) 이력 기준으로 법정 사유 생성
                latest = min(active_records, key=lambda r: r["years_ago"])
                elapsed = latest["years_ago"]
                remaining = round(item.durable_years - elapsed, 1)
                blocked_items.append(
                    {
                        "item_id": item.item_id,
                        "name_ko": item.name_ko,
                        "durable_years": item.durable_years,
                        "years_elapsed": elapsed,
                        "years_remaining": remaining,
                        "active_qty": active_qty,
                        "annual_qty_limit": item.annual_qty_limit,
                        "reason": (
                            f"{item.name_ko}: 내구연한 {item.durable_years}년 중 "
                            f"{_format_years(elapsed)}년 경과, {_format_years(remaining)}년 잔여로 "
                            f"중복 급여 불가"
                        ),
                    }
                )
            elif expired_records and not active_records:
                oldest_expired = min(expired_records, key=lambda r: r["years_ago"])
                elapsed = oldest_expired["years_ago"]
                re_eligible_items.append(
                    {
                        "item_id": item.item_id,
                        "name_ko": item.name_ko,
                        "durable_years": item.durable_years,
                        "years_elapsed": elapsed,
                        "reason": (
                            f"{item.name_ko}: 내구연한 {item.durable_years}년 만료"
                            f"({_format_years(elapsed)}년 경과)로 재구입 가능"
                        ),
                    }
                )
        else:
            used_this_year = sum(r["qty_this_year"] for r in records)
            if used_this_year >= item.annual_qty_limit:
                blocked_items.append(
                    {
                        "item_id": item.item_id,
                        "name_ko": item.name_ko,
                        "durable_years": None,
                        "used_this_year_qty": used_this_year,
                        "annual_qty_limit": item.annual_qty_limit,
                        "reason": (
                            f"{item.name_ko}: 연간 수량 한도 {item.annual_qty_limit}개 전량 소진"
                            f"({used_this_year}개 사용)으로 추가 급여 불가"
                        ),
                    }
                )

    return by_item_id, blocked_items, re_eligible_items


def _match_local_services(tags: set[str], limit: int = 6) -> list[dict[str, Any]]:
    """2026 돌봄통합지원법 4대 분야 지자체 연계 서비스를 매칭한다."""
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for svc in INTEGRATED_CARE_LOCAL_SERVICES_2026:
        matched = [t for t in svc.trigger_tags if t in tags]
        if matched:
            scored.append(
                (
                    len(matched),
                    svc.service_id,
                    {
                        "service_id": svc.service_id,
                        "pillar": svc.pillar,
                        "name_ko": svc.name_ko,
                        "provider_type": svc.provider_type,
                        "matched_triggers": matched,
                        "estimated_monthly_voucher_krw": svc.estimated_monthly_voucher_krw,
                        "summary_ko": svc.summary_ko,
                    },
                )
            )
    scored.sort(key=lambda x: (-x[0], x[1]))
    selected = [entry for _, _, entry in scored[:limit]]
    # 최소한 장기요양 기본 통합재가 연계는 포함되도록 보장
    if not selected:
        default_svc = INTEGRATED_CARE_LOCAL_SERVICES_2026[5]
        selected.append(
            {
                "service_id": default_svc.service_id,
                "pillar": default_svc.pillar,
                "name_ko": default_svc.name_ko,
                "provider_type": default_svc.provider_type,
                "matched_triggers": ["장기요양"],
                "estimated_monthly_voucher_krw": default_svc.estimated_monthly_voucher_krw,
                "summary_ko": default_svc.summary_ko,
            }
        )
    return selected


# ---------------------------------------------------------------------------
# Engine 1: 복지용구·실버커머스 조합 최적화 엔진
# ---------------------------------------------------------------------------

def _solve_exact_equipment_knapsack(
    candidates: list[dict[str, Any]],
    cap_budget_krw: int,
    copay_budget_krw: int | None,
) -> list[dict[str, Any]]:
    """정확한 분기한정법(Branch-and-Bound)으로 0/1 복지용구 최적 조합을 도출한다.

    목적함수: (임상 위험 커버 효용 합계 최대화, 총 본인부담금 최소화, 급여 활용액 최대화)
    제약조건:
      1) 총 공단 급여 한도 차감액 <= cap_budget_krw
      2) copay_budget_krw 지정 시 총 본인부담금 <= copay_budget_krw
      3) 상호 배타 품목군(_MUTUALLY_EXCLUSIVE_GROUPS) 내 최대 1개만 선택
    """
    feasible = [
        c
        for c in candidates
        if c["cap_cost_krw"] <= cap_budget_krw
        and (copay_budget_krw is None or c["senior_copay_krw"] <= copay_budget_krw)
    ]
    if not feasible:
        return []

    # 효율(효용/비용) 내림차순 정렬 -> 상한 가지치기 효율 극대화
    feasible.sort(
        key=lambda c: (
            -(c["clinical_utility"] / max(1, c["cap_cost_krw"])),
            -c["clinical_utility"],
            c["cap_cost_krw"],
            c["item_id"],
        )
    )
    n = len(feasible)

    # 충돌 인덱스 매핑
    conflict_mask = [0] * n
    id_to_idx = {c["item_id"]: idx for idx, c in enumerate(feasible)}
    for group in _MUTUALLY_EXCLUSIVE_GROUPS:
        indices = [id_to_idx[item_id] for item_id in group if item_id in id_to_idx]
        for i in indices:
            for j in indices:
                if i != j:
                    conflict_mask[i] |= 1 << j

    best_key: tuple[int, int, int] = (-1, 0, -1)
    best_mask: int = 0

    def upper_bound(idx: int, rem_cap: int, cur_util: int) -> float:
        bound = float(cur_util)
        cap_left = rem_cap
        for j in range(idx, n):
            cost = feasible[j]["cap_cost_krw"]
            util = feasible[j]["clinical_utility"]
            if cost <= cap_left:
                cap_left -= cost
                bound += util
            else:
                if cost > 0:
                    bound += util * (cap_left / cost)
                break
        return bound

    def dfs(
        idx: int,
        cur_mask: int,
        cur_cap: int,
        cur_copay: int,
        cur_util: int,
    ) -> None:
        nonlocal best_key, best_mask
        cur_key = (cur_util, -cur_copay, cur_cap)
        if cur_key > best_key:
            best_key = cur_key
            best_mask = cur_mask
        if idx == n:
            return
        rem_cap = cap_budget_krw - cur_cap
        if upper_bound(idx, rem_cap, cur_util) + 1e-9 < best_key[0]:
            return

        cand = feasible[idx]
        next_cap = cur_cap + cand["cap_cost_krw"]
        next_copay = cur_copay + cand["senior_copay_krw"]
        if (
            (cur_mask & conflict_mask[idx]) == 0
            and next_cap <= cap_budget_krw
            and (copay_budget_krw is None or next_copay <= copay_budget_krw)
        ):
            dfs(
                idx + 1,
                cur_mask | (1 << idx),
                next_cap,
                next_copay,
                cur_util + cand["clinical_utility"],
            )
        dfs(idx + 1, cur_mask, cur_cap, cur_copay, cur_util)

    dfs(0, 0, 0, 0, 0)

    selected = [feasible[i] for i in range(n) if (best_mask >> i) & 1]
    selected.sort(key=lambda c: (-c["clinical_utility"], c["cap_cost_krw"], c["item_id"]))
    return selected


def optimize_welfare_equipment_commerce(
    grade: str,
    copay_tier: str,
    used_equipment_amount_krw: int = 0,
    remaining_months_in_year: int = 12,
    risk_factors: list[str] | str | None = None,
    prior_purchases: list[dict[str, Any]] | str | None = None,
    smart_priority: bool = True,
    copay_budget_krw: int | None = None,
    include_silver_commerce: bool = True,
    health_conditions: list[str] | str | None = None,
    exclude_items: list[str] | str | None = None,
) -> dict[str, Any]:
    """2026년 연간 160만원 복지용구 한도 및 비급여 실버 커머스 조합을 최적화한다."""
    norm_grade = normalize_grade(grade)
    norm_copay_tier = normalize_copay_tier(copay_tier)
    copay_rate = COPAY_RATES[norm_copay_tier]

    if used_equipment_amount_krw < 0:
        raise ValueError("기사용 복지용구 금액(used_equipment_amount_krw)은 0 이상이어야 합니다.")
    if not (1 <= remaining_months_in_year <= 12):
        raise ValueError("연간 잔여 개월 수(remaining_months_in_year)는 1~12 사이여야 합니다.")
    if copay_budget_krw is not None and copay_budget_krw < 0:
        raise ValueError("본인부담금 예산(copay_budget_krw)은 0 이상이어야 합니다.")

    remaining_cap_before_krw = max(0, ANNUAL_EQUIPMENT_CAP_KRW - used_equipment_amount_krw)

    risk_list = _parse_string_list(risk_factors, "risk_factors")
    condition_list = _parse_string_list(health_conditions, "health_conditions")
    exclude_list = _parse_string_list(exclude_items, "exclude_items")
    prior_list = _parse_object_list(prior_purchases, "prior_purchases")

    expanded_risks = _expand_tags(risk_list + condition_list)
    excluded_ids: set[str] = set()
    for ex in exclude_list:
        found = find_equipment_item(ex)
        if found is not None:
            excluded_ids.add(found.item_id)

    _, blocked_items, re_eligible_items = _extract_prior_usage(prior_list)
    blocked_ids = {b["item_id"] for b in blocked_items}

    dual_mode_comparisons: list[dict[str, Any]] = []
    matched_candidates: list[dict[str, Any]] = []
    confirmation_needed_items: list[dict[str, Any]] = []

    for item in EQUIPMENT_CATALOG_2026:
        if item.item_id in blocked_ids or item.item_id in excluded_ids:
            continue

        matched_risks = [tag for tag in item.risk_tags if tag in expanded_risks]

        # 구입 / 대여 / 겸용 손익분기 판정
        if item.mode == "purchase":
            assert item.purchase_price_krw is not None
            chosen_mode = "purchase"
            cap_cost_krw = item.purchase_price_krw
            mode_reason = "구입 전용 품목"
            monthly_rental_krw = None
        elif item.mode == "rental":
            assert item.monthly_rental_krw is not None
            chosen_mode = "rental"
            cap_cost_krw = item.monthly_rental_krw * remaining_months_in_year
            mode_reason = (
                f"대여 전용 품목 (월 {item.monthly_rental_krw:,}원 × "
                f"{remaining_months_in_year}개월)"
            )
            monthly_rental_krw = item.monthly_rental_krw
        else:
            assert item.purchase_price_krw is not None and item.monthly_rental_krw is not None
            purchase_cost = item.purchase_price_krw
            rental_total = item.monthly_rental_krw * remaining_months_in_year
            break_even_months = round(purchase_cost / item.monthly_rental_krw, 2)
            if rental_total < purchase_cost:
                chosen_mode = "rental"
                cap_cost_krw = rental_total
                savings_krw = purchase_cost - rental_total
                mode_reason = (
                    f"잔여 {remaining_months_in_year}개월 기준 대여({rental_total:,}원)가 "
                    f"구입({purchase_cost:,}원)보다 {savings_krw:,}원 유리 "
                    f"(손익분기 {break_even_months}개월)"
                )
            else:
                chosen_mode = "purchase"
                cap_cost_krw = purchase_cost
                savings_krw = rental_total - purchase_cost
                mode_reason = (
                    f"잔여 {remaining_months_in_year}개월 기준 구입({purchase_cost:,}원)이 "
                    f"대여({rental_total:,}원)보다 {savings_krw:,}원 유리 "
                    f"(손익분기 {break_even_months}개월)"
                )
            monthly_rental_krw = item.monthly_rental_krw
            dual_mode_comparisons.append(
                {
                    "item_id": item.item_id,
                    "name_ko": item.name_ko,
                    "registered_product_available": item.registered_product_available,
                    "remaining_months_in_year": remaining_months_in_year,
                    "purchase_price_krw": purchase_cost,
                    "monthly_rental_krw": item.monthly_rental_krw,
                    "rental_total_for_remaining_months_krw": rental_total,
                    "break_even_months": break_even_months,
                    "recommended_mode": chosen_mode,
                    "savings_vs_alternative_krw": savings_krw,
                    "reason": mode_reason,
                }
            )

        if not item.registered_product_available:
            if matched_risks:
                confirmation_needed_items.append(
                    {
                        "item_id": item.item_id,
                        "name_ko": item.name_ko,
                        "status": "확인 필요",
                        "registered_product_available": False,
                        "is_smart_device": item.is_smart_device,
                        "matched_risks": matched_risks,
                        "note": "고시 품목이나 공단 등록 시판 제품 유무 사전 확인 필요 (2026.09 공단 제품목록 기준 등록 제품 0건)",
                    }
                )
            continue

        applied_copay_rate = _effective_item_copay_rate(item, copay_rate)
        subsidy_krw, copay_krw = _calc_subsidy_and_copay(cap_cost_krw, applied_copay_rate)
        smart_bonus = 30 if (smart_priority and item.is_smart_device) else 0
        clinical_utility = item.base_clinical_utility + (len(matched_risks) * 45) + smart_bonus

        candidate = {
            "item_id": item.item_id,
            "name_ko": item.name_ko,
            "coverage_status": "예비급여 시범사업 복지용구" if item.is_pilot_benefit else "공단 급여 복지용구",
            "commerce_category": item.commerce_category,
            "catalog_mode": item.mode,
            "recommended_mode": chosen_mode,
            "mode_reason": mode_reason,
            "is_smart_device": item.is_smart_device,
            "is_pilot_benefit": item.is_pilot_benefit,
            "registered_product_available": item.registered_product_available,
            "pilot_region_confirmation_required": item.is_pilot_benefit,
            "applied_copay_rate": applied_copay_rate,
            "durable_years": item.durable_years,
            "annual_qty_limit": item.annual_qty_limit,
            "monthly_rental_krw": monthly_rental_krw,
            "cap_cost_krw": cap_cost_krw,
            "nhis_subsidy_krw": subsidy_krw,
            "senior_copay_krw": copay_krw,
            "matched_risks": matched_risks,
            "clinical_utility": clinical_utility,
        }
        if matched_risks:
            matched_candidates.append(candidate)

    # 위험 요인 미입력 또는 매칭 품목 없음 -> 한도 소진용 임의 추천 금지
    needs_risk_assessment = not expanded_risks or not matched_candidates
    if needs_risk_assessment:
        selected_covered: list[dict[str, Any]] = []
        status = "needs_risk_assessment"
        assessment_prompt: str | None = (
            "어르신의 실제 임상·생활 위험 요인(예: 낙상위험, 복약누락, 배회, 욕창위험, 보행불안, 욕실위험 등)을 "
            "먼저 확인해 주세요. 한도 소진 목적의 임의 품목 추천은 제공하지 않습니다."
        )
    else:
        selected_covered = _solve_exact_equipment_knapsack(
            candidates=matched_candidates,
            cap_budget_krw=remaining_cap_before_krw,
            copay_budget_krw=copay_budget_krw,
        )
        status = "ok"
        assessment_prompt = None

    has_pilot_selected = any(c["is_pilot_benefit"] for c in selected_covered)

    selected_covered_total_krw = sum(c["cap_cost_krw"] for c in selected_covered)
    nhis_subsidy_krw = sum(c["nhis_subsidy_krw"] for c in selected_covered)
    senior_copay_krw = sum(c["senior_copay_krw"] for c in selected_covered)
    remaining_cap_after_krw = remaining_cap_before_krw - selected_covered_total_krw
    total_used_after_krw = min(
        ANNUAL_EQUIPMENT_CAP_KRW,
        used_equipment_amount_krw + selected_covered_total_krw,
    )
    cap_utilization_pct = round((total_used_after_krw / ANNUAL_EQUIPMENT_CAP_KRW) * 100, 1)
    rescued_expiring_benefit_krw = nhis_subsidy_krw
    welfare_provider_revenue_krw = selected_covered_total_krw

    # 비급여 민간 실버 커머스 별도 매칭 (공단 급여 한도와 100% 분리)
    matched_silver_commerce: list[dict[str, Any]] = []
    if include_silver_commerce and expanded_risks:
        for product in SILVER_COMMERCE_CATALOG_2026:
            matched_conds = [c for c in product.target_conditions if c in expanded_risks]
            if matched_conds:
                matched_silver_commerce.append(
                    {
                        "product_id": product.product_id,
                        "name_ko": product.name_ko,
                        "coverage_status": product.coverage_status,
                        "commerce_category": product.commerce_category,
                        "billing_type": product.billing_type,
                        "price_krw": product.price_krw,
                        "unit_description": product.unit_description,
                        "matched_conditions": matched_conds,
                        "nhis_cap_deduction_krw": 0,
                    }
                )

    private_silver_commerce_monthly_krw = sum(
        p["price_krw"] for p in matched_silver_commerce if p["billing_type"] == "monthly"
    )
    private_silver_commerce_one_time_krw = sum(
        p["price_krw"] for p in matched_silver_commerce if p["billing_type"] == "one_time"
    )
    private_silver_commerce_first_month_total_krw = (
        private_silver_commerce_monthly_krw + private_silver_commerce_one_time_krw
    )
    total_commerce_conversion_krw = (
        welfare_provider_revenue_krw + private_silver_commerce_first_month_total_krw
    )

    return {
        "status": status,
        "assessment_prompt": assessment_prompt,
        "statutory_year": 2026,
        "grade": norm_grade,
        "copay_tier": norm_copay_tier,
        "copay_rate": copay_rate,
        "pilot_region_confirmation_required": has_pilot_selected,
        "pilot_benefit_notice": PILOT_BENEFIT_REGION_NOTICE if has_pilot_selected else None,
        "annual_equipment_cap_krw": ANNUAL_EQUIPMENT_CAP_KRW,
        "used_equipment_amount_krw": used_equipment_amount_krw,
        "remaining_months_in_year": remaining_months_in_year,
        "remaining_cap_before_krw": remaining_cap_before_krw,
        "selected_covered_total_krw": selected_covered_total_krw,
        "nhis_subsidy_krw": nhis_subsidy_krw,
        "senior_copay_krw": senior_copay_krw,
        "remaining_cap_after_krw": remaining_cap_after_krw,
        "cap_utilization_pct": cap_utilization_pct,
        "rescued_expiring_benefit_krw": rescued_expiring_benefit_krw,
        "welfare_provider_revenue_krw": welfare_provider_revenue_krw,
        "private_silver_commerce_monthly_krw": private_silver_commerce_monthly_krw,
        "private_silver_commerce_one_time_krw": private_silver_commerce_one_time_krw,
        "private_silver_commerce_first_month_total_krw": private_silver_commerce_first_month_total_krw,
        "total_commerce_conversion_krw": total_commerce_conversion_krw,
        "selected_covered_equipment": selected_covered,
        "confirmation_needed_items": confirmation_needed_items,
        "blocked_items": blocked_items,
        "re_eligible_items": re_eligible_items,
        "dual_mode_comparisons": dual_mode_comparisons,
        "private_silver_commerce_recommendations": matched_silver_commerce,
        "separation_notice": (
            "공단 급여 복지용구(연 160만원 한도 내 본인부담률 적용, 예비급여 시범사업은 일반 30%)와 "
            "비급여 민간 실버 커머스(전액 자부담, 공단 한도 미차감)를 엄격히 분리 산출했습니다."
        ),
        "fallback_general_pool_used": False,
    }


# ---------------------------------------------------------------------------
# Engine 2: 2026 재가급여 + 돌봄통합지원 최적 케어플랜 엔진
# ---------------------------------------------------------------------------

def _resolve_visit_care_minutes(minutes: int) -> int:
    if minutes in VISIT_CARE_FEES_2026:
        return minutes
    valid = sorted(VISIT_CARE_FEES_2026.keys())
    raise ValueError(f"방문요양 시간은 {valid}분 단위여야 합니다. 입력값: {minutes}")


_ALLOWED_SCHEDULE_KEYS: frozenset[str] = frozenset(
    {"day_night_care", "visit_care", "visit_nurse", "visit_bath"}
)
_ADDITIONAL_CAP_ELIGIBLE_DN_TIERS: frozenset[str] = frozenset(
    {"8_10h", "10_13h", "13h_plus"}
)


def _resolve_day_night_tier(tier: str) -> str:
    cleaned = tier.strip().replace(" ", "")
    aliases = {
        "3~6시간": "3_6h",
        "3-6h": "3_6h",
        "3_6h": "3_6h",
        "6~8시간": "6_8h",
        "6-8h": "6_8h",
        "6_8h": "6_8h",
        "8~10시간": "8_10h",
        "8-10h": "8_10h",
        "8_10h": "8_10h",
        "10~13시간": "10_13h",
        "10-13h": "10_13h",
        "10_13h": "10_13h",
        "13시간초과": "13h_plus",
        "13시간이상": "13h_plus",
        "13h+": "13h_plus",
        "13h_plus": "13h_plus",
    }
    resolved = aliases.get(cleaned)
    if resolved is None:
        raise ValueError(
            f"주야간보호 이용시간 구분 오류: '{tier}'. 허용값: 3_6h, 6_8h, 8_10h, 10_13h, 13h_plus"
        )
    return resolved


def _resolve_bath_type(bath_type: str) -> str:
    cleaned = bath_type.strip().replace(" ", "")
    if cleaned in VISIT_BATH_FEES_2026:
        return cleaned
    valid = ", ".join(VISIT_BATH_FEES_2026.keys())
    raise ValueError(f"방문목욕 유형 오류: '{bath_type}'. 허용값: {valid}")


def _resolve_nurse_duration(duration: str) -> str:
    cleaned = duration.strip().replace(" ", "")
    if cleaned in VISIT_NURSE_FEES_2026:
        return cleaned
    valid = ", ".join(VISIT_NURSE_FEES_2026.keys())
    raise ValueError(f"방문간호 시간 구분 오류: '{duration}'. 허용값: {valid}")


def _evaluate_requested_schedule(
    grade: str,
    copay_rate: float,
    monthly_cap_krw: int,
    schedule: dict[str, Any],
    weeks_per_month: int,
    apply_day_night_additional_cap: bool = False,
) -> dict[str, Any]:
    """요청된 월간/주간 재가급여 스케줄의 정확한 법정 수가, 자격, 추가한도 및 초과 페널티를 계산한다."""
    if not schedule:
        raise ValueError(
            "재가급여 스케줄이 비어 있습니다. 최소 1개 이상의 서비스 키를 입력하거나 None을 전달해 주세요. "
            f"허용 키: {', '.join(sorted(_ALLOWED_SCHEDULE_KEYS))}"
        )

    unknown_keys = sorted(set(schedule.keys()) - _ALLOWED_SCHEDULE_KEYS)
    if unknown_keys:
        raise ValueError(
            f"지원하지 않는 재가급여 스케줄 키가 포함되었습니다: {', '.join(unknown_keys)}. "
            f"허용 키: {', '.join(sorted(_ALLOWED_SCHEDULE_KEYS))}"
        )

    items: list[dict[str, Any]] = []
    ineligible_services: list[dict[str, Any]] = []
    allowed_services = GRADE_ALLOWED_HOME_CARE_SERVICES_2026[grade]
    total_cost_krw = 0
    total_hours = 0.0
    dn_qualifying_days = 0

    # 주야간보호
    if "day_night_care" in schedule and schedule["day_night_care"] is not None:
        dn = schedule["day_night_care"]
        if not isinstance(dn, dict):
            raise ValueError("day_night_care 항목은 JSON 객체(dict)여야 합니다.")
        tier = _resolve_day_night_tier(str(dn.get("duration", dn.get("tier", "8_10h"))))
        if "sessions_per_month" in dn or "days_per_month" in dn:
            count = int(dn.get("sessions_per_month", dn.get("days_per_month", 0)))
        else:
            count = int(dn.get("days_per_week", dn.get("sessions_per_week", 0))) * weeks_per_month
        if count < 0:
            raise ValueError(f"주야간보호 이용 횟수는 0 이상이어야 합니다: {count}")
        if count > 0:
            unit_fee = DAY_NIGHT_CARE_FEES_2026[grade][tier]
            subtotal = unit_fee * count
            hours = round(DAY_NIGHT_DURATION_HOURS[tier] * count, 1)
            total_cost_krw += subtotal
            total_hours += hours
            if tier in _ADDITIONAL_CAP_ELIGIBLE_DN_TIERS:
                dn_qualifying_days += count
            items.append(
                {
                    "service": "주야간보호",
                    "tier_or_unit": tier,
                    "monthly_sessions": count,
                    "unit_fee_krw": unit_fee,
                    "monthly_cost_krw": subtotal,
                    "monthly_care_hours": hours,
                }
            )

    # 방문요양
    if "visit_care" in schedule and schedule["visit_care"] is not None:
        vc = schedule["visit_care"]
        if not isinstance(vc, dict):
            raise ValueError("visit_care 항목은 JSON 객체(dict)여야 합니다.")
        minutes = _resolve_visit_care_minutes(int(vc.get("minutes", 180)))
        if "sessions_per_month" in vc:
            count = int(vc["sessions_per_month"])
        else:
            count = int(vc.get("sessions_per_week", vc.get("days_per_week", 0))) * weeks_per_month
        if count < 0:
            raise ValueError(f"방문요양 이용 횟수는 0 이상이어야 합니다: {count}")
        if count > 0:
            unit_fee = VISIT_CARE_FEES_2026[minutes]
            subtotal = unit_fee * count
            hours = round((minutes / 60.0) * count, 1)
            total_cost_krw += subtotal
            total_hours += hours
            line_item = {
                "service": "방문요양",
                "tier_or_unit": f"{minutes}분",
                "monthly_sessions": count,
                "unit_fee_krw": unit_fee,
                "monthly_cost_krw": subtotal,
                "monthly_care_hours": hours,
            }
            items.append(line_item)
            if "방문요양" not in allowed_services:
                ineligible_services.append(
                    {
                        "service": "방문요양",
                        "monthly_cost_krw": subtotal,
                        "reason": (
                            f"{grade}은(는) 2026년 장기요양 급여 제공기준상 일반 방문요양 급여 대상이 아니므로 "
                            "주야간보호 중심으로 이용해야 합니다."
                        ),
                    }
                )

    # 방문간호
    if "visit_nurse" in schedule and schedule["visit_nurse"] is not None:
        vn = schedule["visit_nurse"]
        if not isinstance(vn, dict):
            raise ValueError("visit_nurse 항목은 JSON 객체(dict)여야 합니다.")
        dur = _resolve_nurse_duration(str(vn.get("duration", "60분미만")))
        if "sessions_per_month" in vn:
            count = int(vn["sessions_per_month"])
        else:
            count = int(vn.get("sessions_per_week", 0)) * weeks_per_month
        if count < 0:
            raise ValueError(f"방문간호 이용 횟수는 0 이상이어야 합니다: {count}")
        if count > 0:
            unit_fee = VISIT_NURSE_FEES_2026[dur]
            subtotal = unit_fee * count
            hours = round(VISIT_NURSE_DURATION_HOURS[dur] * count, 2)
            total_cost_krw += subtotal
            total_hours += hours
            items.append(
                {
                    "service": "방문간호",
                    "tier_or_unit": dur,
                    "monthly_sessions": count,
                    "unit_fee_krw": unit_fee,
                    "monthly_cost_krw": subtotal,
                    "monthly_care_hours": hours,
                }
            )

    # 방문목욕
    if "visit_bath" in schedule and schedule["visit_bath"] is not None:
        vb = schedule["visit_bath"]
        if not isinstance(vb, dict):
            raise ValueError("visit_bath 항목은 JSON 객체(dict)여야 합니다.")
        btype = _resolve_bath_type(str(vb.get("bath_type", vb.get("type", "차량내"))))
        if "sessions_per_month" in vb:
            count = int(vb["sessions_per_month"])
        else:
            count = int(vb.get("sessions_per_week", 0)) * weeks_per_month
        if count < 0:
            raise ValueError(f"방문목욕 이용 횟수는 0 이상이어야 합니다: {count}")
        if count > 0:
            unit_fee = VISIT_BATH_FEES_2026[btype]
            subtotal = unit_fee * count
            hours = round(1.0 * count, 1)
            total_cost_krw += subtotal
            total_hours += hours
            items.append(
                {
                    "service": "방문목욕",
                    "tier_or_unit": btype,
                    "monthly_sessions": count,
                    "unit_fee_krw": unit_fee,
                    "monthly_cost_krw": subtotal,
                    "monthly_care_hours": hours,
                }
            )

    # 2026년 주야간보호 월 15일 이상(1일 8시간 이상) 월 한도 추가 산정 (1·2등급 +10%, 3·4·5등급 +20%)
    add_rate = GRADE_ADDITIONAL_CAP_RATE_2026[grade]
    additional_cap_eligible = dn_qualifying_days >= 15 and add_rate > 0.0
    effective_cap_if_additional_applied_krw = (
        int(round(monthly_cap_krw * (1.0 + add_rate)))
        if additional_cap_eligible
        else monthly_cap_krw
    )
    additional_cap_applied = bool(apply_day_night_additional_cap and additional_cap_eligible)
    effective_monthly_cap_krw = (
        effective_cap_if_additional_applied_krw if additional_cap_applied else monthly_cap_krw
    )
    additional_cap_conditions = (
        [
            f"주야간보호 1일 8시간 이상 월 {dn_qualifying_days}일 이용(기준 15일 이상 충족)",
            "가족인 요양보호사 급여 미이용 등 공단 월 한도액 추가산정 요건 충족 확인 필수",
        ]
        if additional_cap_eligible
        else []
    )

    covered_within_cap_krw = min(total_cost_krw, effective_monthly_cap_krw)
    excess_over_cap_krw = max(0, total_cost_krw - effective_monthly_cap_krw)
    excess_if_additional_cap_applied_krw = max(
        0, total_cost_krw - effective_cap_if_additional_applied_krw
    )
    nhis_subsidy_krw, copay_within_cap_krw = _calc_subsidy_and_copay(
        covered_within_cap_krw, copay_rate
    )
    total_out_of_pocket_krw = copay_within_cap_krw + excess_over_cap_krw

    return {
        "line_items": items,
        "ineligible_services": ineligible_services,
        "monthly_total_cost_krw": total_cost_krw,
        "monthly_total_care_hours": round(total_hours, 1),
        "base_monthly_cap_krw": monthly_cap_krw,
        "additional_cap_eligible": additional_cap_eligible,
        "additional_cap_rate": add_rate if additional_cap_eligible else 0.0,
        "effective_cap_if_additional_applied_krw": effective_cap_if_additional_applied_krw,
        "additional_cap_applied": additional_cap_applied,
        "effective_monthly_cap_krw": effective_monthly_cap_krw,
        "additional_cap_conditions": additional_cap_conditions,
        "covered_within_cap_krw": covered_within_cap_krw,
        "excess_over_cap_krw": excess_over_cap_krw,
        "excess_if_additional_cap_applied_krw": excess_if_additional_cap_applied_krw,
        "is_over_cap": excess_over_cap_krw > 0,
        "nhis_subsidy_krw": nhis_subsidy_krw,
        "copay_within_cap_krw": copay_within_cap_krw,
        "total_out_of_pocket_krw": total_out_of_pocket_krw,
    }


def optimize_home_care_plan(
    grade: str,
    copay_tier: str,
    care_needs: list[str] | str | None = None,
    prefer_day_night_care: bool = True,
    need_visit_nurse: bool | None = None,
    need_visit_bath: bool | None = None,
    requested_schedule: dict[str, Any] | str | None = None,
    local_voucher_krw: int = 0,
    weeks_per_month: int = 4,
    apply_day_night_additional_cap: bool = False,
) -> dict[str, Any]:
    """2026년 월 재가급여 한도 내 최적 케어플랜을 설계하고, 초과 요청 시 100% 자부담 페널티를 진단·절감한다."""
    norm_grade = normalize_grade(grade)
    norm_copay_tier = normalize_copay_tier(copay_tier)
    copay_rate = COPAY_RATES[norm_copay_tier]
    base_monthly_cap_krw = GRADE_MONTHLY_CAP_2026[norm_grade]
    add_cap_rate = GRADE_ADDITIONAL_CAP_RATE_2026[norm_grade]
    max_additional_cap_krw = int(round(base_monthly_cap_krw * (1.0 + add_cap_rate)))
    allowed_services = GRADE_ALLOWED_HOME_CARE_SERVICES_2026[norm_grade]
    allow_visit_care = "방문요양" in allowed_services

    if local_voucher_krw < 0:
        raise ValueError("지자체 바우처 금액(local_voucher_krw)은 0 이상이어야 합니다.")
    if weeks_per_month < 1 or weeks_per_month > 5:
        raise ValueError("월 기준 주 수(weeks_per_month)는 1~5 사이여야 합니다.")

    needs_list = _parse_string_list(care_needs, "care_needs")
    expanded_needs = _expand_tags(needs_list)
    parsed_request = _parse_dict(requested_schedule, "requested_schedule")

    requested_audit = (
        _evaluate_requested_schedule(
            grade=norm_grade,
            copay_rate=copay_rate,
            monthly_cap_krw=base_monthly_cap_krw,
            schedule=parsed_request,
            weeks_per_month=weeks_per_month,
            apply_day_night_additional_cap=apply_day_night_additional_cap,
        )
        if parsed_request is not None
        else None
    )

    # 임상 필요도 판정
    auto_nurse = bool(
        expanded_needs & {"만성질환", "당뇨", "고혈압", "욕창위험", "복약누락", "퇴원직후", "와상"}
    ) or (parsed_request is not None and "visit_nurse" in parsed_request)
    use_nurse = auto_nurse if need_visit_nurse is None else need_visit_nurse

    auto_bath = bool(
        expanded_needs & {"목욕불편", "와상", "거동불편", "욕실위험"}
    ) or (parsed_request is not None and "visit_bath" in parsed_request)
    use_bath = auto_bath if need_visit_bath is None else need_visit_bath

    # 인지지원등급은 일반 방문요양 불가이므로 주야간보호를 강제 허용, 그 외는 와상/보행불가 시 방문 중심
    if not allow_visit_care:
        allow_day_night = True
    else:
        allow_day_night = prefer_day_night_care and not bool(expanded_needs & {"와상", "보행불가"})

    # 1단계: 임상 필수 앵커 (방문간호·방문목욕) 배정
    anchor_items: list[dict[str, Any]] = []
    anchor_cost = 0
    anchor_hours = 0.0

    if use_nurse:
        nurse_dur = "60분미만"
        if parsed_request and isinstance(parsed_request.get("visit_nurse"), dict):
            nurse_dur = _resolve_nurse_duration(
                str(parsed_request["visit_nurse"].get("duration", "60분미만"))
            )
        nurse_sessions = 2 if norm_grade == "인지지원등급" else 4
        nurse_fee = VISIT_NURSE_FEES_2026[nurse_dur]
        while nurse_sessions > 0 and anchor_cost + nurse_fee * nurse_sessions > base_monthly_cap_krw * 0.35:
            nurse_sessions -= 1
        if nurse_sessions > 0:
            cost = nurse_fee * nurse_sessions
            hrs = round(VISIT_NURSE_DURATION_HOURS[nurse_dur] * nurse_sessions, 2)
            anchor_cost += cost
            anchor_hours += hrs
            anchor_items.append(
                {
                    "service": "방문간호",
                    "tier_or_unit": nurse_dur,
                    "monthly_sessions": nurse_sessions,
                    "unit_fee_krw": nurse_fee,
                    "monthly_cost_krw": cost,
                    "monthly_care_hours": hrs,
                }
            )

    if use_bath:
        bath_type = "가정내"
        if parsed_request and isinstance(parsed_request.get("visit_bath"), dict):
            bath_type = _resolve_bath_type(
                str(parsed_request["visit_bath"].get("bath_type", "가정내"))
            )
        bath_sessions = 2 if norm_grade in {"5등급", "인지지원등급"} else 4
        bath_fee = VISIT_BATH_FEES_2026[bath_type]
        while bath_sessions > 0 and anchor_cost + bath_fee * bath_sessions > base_monthly_cap_krw * 0.45:
            bath_sessions -= 1
        if bath_sessions > 0:
            cost = bath_fee * bath_sessions
            hrs = round(1.0 * bath_sessions, 1)
            anchor_cost += cost
            anchor_hours += hrs
            anchor_items.append(
                {
                    "service": "방문목욕",
                    "tier_or_unit": bath_type,
                    "monthly_sessions": bath_sessions,
                    "unit_fee_krw": bath_fee,
                    "monthly_cost_krw": cost,
                    "monthly_care_hours": hrs,
                }
            )

    # 2단계: 잔여 한도 내 주야간보호 + 방문요양 정확한 전역 조합 탐색 (한도 초과 0원 보장)
    max_search_cap = (
        max_additional_cap_krw
        if (apply_day_night_additional_cap and allow_day_night and add_cap_rate > 0.0)
        else base_monthly_cap_krw
    )
    best_score: tuple[float, int] = (-1.0, -1)
    best_core: list[dict[str, Any]] = []
    best_core_cost = 0
    best_core_hours = 0.0
    best_effective_cap = base_monthly_cap_krw
    best_add_eligible = False

    dn_tiers = ("8_10h", "10_13h", "6_8h", "3_6h") if allow_day_night else ()
    vc_minutes_candidates = (180, 150, 120, 210, 240, 90, 60, 30)

    # 주야간보호 0일 포함 탐색
    dn_options: list[tuple[str | None, int, int, float]] = [(None, 0, 0, 0.0)]
    for tier in dn_tiers:
        unit_fee = DAY_NIGHT_CARE_FEES_2026[norm_grade][tier]
        max_days = min(22, max(0, max_search_cap - anchor_cost) // unit_fee)
        for days in range(1, max_days + 1):
            dn_options.append(
                (tier, days, unit_fee * days, DAY_NIGHT_DURATION_HOURS[tier] * days)
            )

    cognitive_bonus_weight = 18.0 if bool(expanded_needs & {"치매", "인지저하", "배회", "고립", "독거"}) else 6.0

    for dn_tier, dn_days, dn_cost, dn_hours in dn_options:
        cand_add_eligible = (
            dn_tier in _ADDITIONAL_CAP_ELIGIBLE_DN_TIERS
            and dn_days >= 15
            and add_cap_rate > 0.0
        )
        cand_cap = (
            max_additional_cap_krw
            if (apply_day_night_additional_cap and cand_add_eligible)
            else base_monthly_cap_krw
        )
        if anchor_cost + dn_cost > cand_cap:
            continue

        rem_after_dn = cand_cap - anchor_cost - dn_cost
        max_vc_days = max(0, 26 - dn_days)

        # 방문요양 0회 옵션 평가
        util_ratio = (anchor_cost + dn_cost) / cand_cap
        dn_fit = cognitive_bonus_weight if dn_days >= 8 else (cognitive_bonus_weight * 0.4 if dn_days > 0 else 0.0)
        score_no_vc = (dn_hours * 10.0) + dn_fit + (util_ratio * 25.0)
        if (score_no_vc, anchor_cost + dn_cost) > best_score:
            best_score = (score_no_vc, anchor_cost + dn_cost)
            best_core_cost = dn_cost
            best_core_hours = dn_hours
            best_effective_cap = cand_cap
            best_add_eligible = cand_add_eligible
            best_core = (
                [
                    {
                        "service": "주야간보호",
                        "tier_or_unit": dn_tier,
                        "monthly_sessions": dn_days,
                        "unit_fee_krw": DAY_NIGHT_CARE_FEES_2026[norm_grade][dn_tier],
                        "monthly_cost_krw": dn_cost,
                        "monthly_care_hours": round(dn_hours, 1),
                    }
                ]
                if dn_tier is not None and dn_days > 0
                else []
            )

        if not allow_visit_care or max_vc_days == 0 or rem_after_dn < VISIT_CARE_FEES_2026[30]:
            continue

        for vc_min in vc_minutes_candidates:
            vc_fee = VISIT_CARE_FEES_2026[vc_min]
            vc_sessions = min(max_vc_days, rem_after_dn // vc_fee)
            if vc_sessions <= 0:
                continue
            vc_cost = vc_fee * vc_sessions
            vc_hours = (vc_min / 60.0) * vc_sessions
            tot_cost = anchor_cost + dn_cost + vc_cost
            assert tot_cost <= cand_cap

            # 균형 잡힌 주야간+방문요양(주말/저녁 돌봄 공백 해소)에 가산
            balance_bonus = 15.0 if (dn_days > 0 and vc_sessions >= 4) else 0.0
            practical_duration_bonus = 8.0 if 120 <= vc_min <= 180 else 0.0
            util_ratio = tot_cost / cand_cap
            score = (
                (dn_hours + vc_hours) * 10.0
                + dn_fit
                + balance_bonus
                + practical_duration_bonus
                + (util_ratio * 25.0)
            )
            if (score, tot_cost) > best_score:
                best_score = (score, tot_cost)
                best_core_cost = dn_cost + vc_cost
                best_core_hours = dn_hours + vc_hours
                best_effective_cap = cand_cap
                best_add_eligible = cand_add_eligible
                core_lines: list[dict[str, Any]] = []
                if dn_tier is not None and dn_days > 0:
                    core_lines.append(
                        {
                            "service": "주야간보호",
                            "tier_or_unit": dn_tier,
                            "monthly_sessions": dn_days,
                            "unit_fee_krw": DAY_NIGHT_CARE_FEES_2026[norm_grade][dn_tier],
                            "monthly_cost_krw": dn_cost,
                            "monthly_care_hours": round(dn_hours, 1),
                        }
                    )
                core_lines.append(
                    {
                        "service": "방문요양",
                        "tier_or_unit": f"{vc_min}분",
                        "monthly_sessions": vc_sessions,
                        "unit_fee_krw": vc_fee,
                        "monthly_cost_krw": vc_cost,
                        "monthly_care_hours": round(vc_hours, 1),
                    }
                )
                best_core = core_lines

    optimized_lines = best_core + anchor_items
    optimized_total_cost_krw = anchor_cost + best_core_cost
    optimized_total_hours = round(anchor_hours + best_core_hours, 1)
    effective_monthly_cap_krw = best_effective_cap
    overage_krw = max(0, optimized_total_cost_krw - effective_monthly_cap_krw)
    remaining_cap_krw = effective_monthly_cap_krw - optimized_total_cost_krw
    cap_utilization_pct = round((optimized_total_cost_krw / effective_monthly_cap_krw) * 100, 1)

    opt_subsidy_krw, opt_copay_krw = _calc_subsidy_and_copay(
        optimized_total_cost_krw, copay_rate
    )
    voucher_applied_krw = min(local_voucher_krw, opt_copay_krw)
    net_out_of_pocket_krw = opt_copay_krw - voucher_applied_krw

    integrated_care_services = _match_local_services(expanded_needs | {"장기요양"})

    opt_additional_applied = bool(apply_day_night_additional_cap and best_add_eligible)
    effective_cap_if_additional = (
        max_additional_cap_krw if best_add_eligible else base_monthly_cap_krw
    )
    additional_cap_conditions = (
        [
            "주야간보호 월 15일 이상·1일 8시간 이상 이용",
            "가족인 요양보호사 급여 미이용 등 공단 월 한도액 추가산정 요건 충족 확인 필수",
        ]
        if best_add_eligible
        else []
    )

    comparison: dict[str, Any] | None = None
    if requested_audit is not None:
        if requested_audit["is_over_cap"] and requested_audit["additional_cap_eligible"] and not requested_audit["additional_cap_applied"]:
            verdict_msg = (
                f"기본 월 한도({base_monthly_cap_krw:,}원) 기준 {requested_audit['excess_over_cap_krw']:,}원 초과이나, "
                f"주야간보호 월 15일 이상(8시간+) 추가한도({int(requested_audit['additional_cap_rate'] * 100)}%, "
                f"{requested_audit['effective_cap_if_additional_applied_krw']:,}원) 요건 충족 시 초과액은 "
                f"{requested_audit['excess_if_additional_cap_applied_krw']:,}원입니다. "
                "가족요양 미이용 등 공단 추가산정 요건을 확인하거나 기본 한도 내 최적 플랜을 선택하세요."
            )
        elif requested_audit["is_over_cap"]:
            verdict_msg = (
                f"기존 요청 스케줄은 월 한도를 {requested_audit['excess_over_cap_krw']:,}원 초과하여 "
                f"100% 전액 본인부담 페널티가 발생합니다. 최적 케어플랜으로 조정 시 초과 페널티 "
                f"{requested_audit['excess_over_cap_krw']:,}원을 0원으로 절감할 수 있습니다."
            )
        else:
            verdict_msg = (
                "기존 요청 스케줄은 월 법정 한도 이내입니다. 총 돌봄시간과 임상 적합도를 높인 비교 대안을 함께 제시합니다."
            )

        comparison = {
            "requested_excess_over_cap_krw": requested_audit["excess_over_cap_krw"],
            "requested_excess_if_additional_cap_applied_krw": requested_audit[
                "excess_if_additional_cap_applied_krw"
            ],
            "saved_overage_penalty_krw": requested_audit["excess_over_cap_krw"],
            "requested_total_out_of_pocket_krw": requested_audit["total_out_of_pocket_krw"],
            "optimized_net_out_of_pocket_krw": net_out_of_pocket_krw,
            "net_out_of_pocket_savings_krw": (
                requested_audit["total_out_of_pocket_krw"] - net_out_of_pocket_krw
            ),
            "verdict": verdict_msg,
        }

    return {
        "statutory_year": 2026,
        "monthly_basis": f"월 {weeks_per_month}주 기준",
        "grade": norm_grade,
        "allowed_home_care_services": sorted(allowed_services),
        "copay_tier": norm_copay_tier,
        "copay_rate": copay_rate,
        "base_monthly_cap_krw": base_monthly_cap_krw,
        "monthly_cap_krw": effective_monthly_cap_krw,
        "additional_cap_eligible": best_add_eligible,
        "additional_cap_rate": add_cap_rate if best_add_eligible else 0.0,
        "effective_cap_if_additional_applied_krw": effective_cap_if_additional,
        "additional_cap_applied": opt_additional_applied,
        "additional_cap_conditions": additional_cap_conditions,
        "requested_schedule_audit": requested_audit,
        "optimized_plan": {
            "line_items": optimized_lines,
            "monthly_total_cost_krw": optimized_total_cost_krw,
            "monthly_total_care_hours": optimized_total_hours,
            "overage_krw": overage_krw,
            "remaining_cap_krw": remaining_cap_krw,
            "cap_utilization_pct": cap_utilization_pct,
            "nhis_subsidy_krw": opt_subsidy_krw,
            "senior_copay_before_voucher_krw": opt_copay_krw,
            "local_voucher_applied_krw": voucher_applied_krw,
            "net_out_of_pocket_krw": net_out_of_pocket_krw,
        },
        "overage_savings_comparison": comparison,
        "integrated_care_2026_services": integrated_care_services,
    }


# ---------------------------------------------------------------------------
# Engine 3: 요양보호사 케어로그 시계열 위험 분석·리포트 생성 엔진
# ---------------------------------------------------------------------------

def _mean_optional(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return (sum(present) / len(present)) if present else None


def _try_parse_iso_date(date_str: str) -> date | None:
    try:
        return date.fromisoformat(date_str[:10])
    except ValueError:
        return None


def analyze_care_log_risk_and_trend(
    logs: list[dict[str, Any]] | str,
    senior_name: str = "어르신",
    grade: str | None = None,
    living_alone: bool = False,
) -> dict[str, Any]:
    """요양보호사 일일 케어로그 시계열을 결정론적으로 분석하여 위험도·SLA·알림장·모니터링 데이터를 산출한다."""
    parsed_logs = _parse_object_list(logs, "logs")
    if not parsed_logs:
        raise ValueError("분석할 케어로그(logs)가 최소 1건 이상 필요합니다.")

    norm_grade = normalize_grade(grade) if grade else None
    living_alone_flag = bool(_parse_bool(living_alone, "living_alone", allow_none=False))

    # 날짜별 원시 관찰값 수집 (결측치는 미측정 None 보존, 임의 정상값 채움 금지)
    raw_by_date: dict[str, list[dict[str, Any]]] = {}
    for idx, entry in enumerate(parsed_logs):
        date_str = str(entry.get("date", f"day-{idx + 1:02d}")).strip()
        if not date_str:
            date_str = f"day-{idx + 1:02d}"

        meal_raw = entry.get("meal_pct")
        if meal_raw is None or str(meal_raw).strip() == "":
            meal_pct: float | None = None
        else:
            meal_pct = float(meal_raw)
            if not (0.0 <= meal_pct <= 100.0):
                raise ValueError(f"logs[{idx}].meal_pct는 0~100 사이여야 합니다: {meal_pct}")

        med_taken = _parse_bool(entry.get("med_taken"), f"logs[{idx}].med_taken", allow_none=True)

        sleep_raw = entry.get("sleep_hours")
        if sleep_raw is None or str(sleep_raw).strip() == "":
            sleep_hours: float | None = None
        else:
            sleep_hours = float(sleep_raw)
            if not (0.0 <= sleep_hours <= 24.0):
                raise ValueError(f"logs[{idx}].sleep_hours는 0~24 사이여야 합니다: {sleep_hours}")

        fall_raw = entry.get("fall_incidents", 0)
        fall_incidents = int(fall_raw) if fall_raw is not None and str(fall_raw).strip() != "" else 0
        if fall_incidents < 0:
            raise ValueError(f"logs[{idx}].fall_incidents는 0 이상이어야 합니다: {fall_incidents}")

        wandering_raw = entry.get("wandering_incidents", 0)
        wandering_incidents = (
            int(wandering_raw) if wandering_raw is not None and str(wandering_raw).strip() != "" else 0
        )
        if wandering_incidents < 0:
            raise ValueError(
                f"logs[{idx}].wandering_incidents는 0 이상이어야 합니다: {wandering_incidents}"
            )

        mood_raw = entry.get("mood_score")
        if mood_raw is None or str(mood_raw).strip() == "":
            mood_score: float | None = None
        else:
            mood_score = float(mood_raw)
            if not (1.0 <= mood_score <= 5.0):
                raise ValueError(f"logs[{idx}].mood_score는 1~5 사이여야 합니다: {mood_score}")

        bp_raw = entry.get("bp_systolic")
        if bp_raw is None or str(bp_raw).strip() == "":
            bp_systolic: int | None = None
        else:
            bp_systolic = int(bp_raw)
            if not (40 <= bp_systolic <= 300):
                raise ValueError(f"logs[{idx}].bp_systolic는 40~300 사이여야 합니다: {bp_systolic}")

        notes = str(entry.get("notes", "")).strip()
        raw_by_date.setdefault(date_str, []).append(
            {
                "date": date_str,
                "meal_pct": meal_pct,
                "med_taken": med_taken,
                "sleep_hours": sleep_hours,
                "fall_incidents": fall_incidents,
                "wandering_incidents": wandering_incidents,
                "mood_score": mood_score,
                "bp_systolic": bp_systolic,
                "notes": notes,
            }
        )

    # 동일 날짜 중복 기록 병합 후 날짜 오름차순 정렬
    normalized: list[dict[str, Any]] = []
    for date_str in sorted(raw_by_date.keys()):
        rows = raw_by_date[date_str]
        med_vals = [r["med_taken"] for r in rows if r["med_taken"] is not None]
        if not med_vals:
            day_med: bool | None = None
        elif any(v is False for v in med_vals):
            day_med = False
        else:
            day_med = True

        day_bps = [r["bp_systolic"] for r in rows if r["bp_systolic"] is not None]
        day_notes = " / ".join(r["notes"] for r in rows if r["notes"])
        normalized.append(
            {
                "date": date_str,
                "parsed_date": _try_parse_iso_date(date_str),
                "meal_pct": _mean_optional([r["meal_pct"] for r in rows]),
                "med_taken": day_med,
                "sleep_hours": _mean_optional([r["sleep_hours"] for r in rows]),
                "fall_incidents": sum(r["fall_incidents"] for r in rows),
                "wandering_incidents": sum(r["wandering_incidents"] for r in rows),
                "mood_score": _mean_optional([r["mood_score"] for r in rows]),
                "bp_systolic_max": max(day_bps) if day_bps else None,
                "bp_systolic_min": min(day_bps) if day_bps else None,
                "bp_values": day_bps,
                "notes": day_notes,
            }
        )

    n = len(normalized)
    if n >= 2:
        mid = n // 2
        first_half = normalized[:mid]
        second_half = normalized[mid:]
    else:
        first_half = normalized
        second_half = normalized

    first_meal_avg = _mean_optional([r["meal_pct"] for r in first_half])
    second_meal_avg = _mean_optional([r["meal_pct"] for r in second_half])
    meal_delta_pct = (
        round(second_meal_avg - first_meal_avg, 1)
        if first_meal_avg is not None and second_meal_avg is not None
        else None
    )

    first_sleep_avg = _mean_optional([r["sleep_hours"] for r in first_half])
    second_sleep_avg = _mean_optional([r["sleep_hours"] for r in second_half])
    sleep_delta_hours = (
        round(second_sleep_avg - first_sleep_avg, 2)
        if first_sleep_avg is not None and second_sleep_avg is not None
        else None
    )

    observed_med_rows = [r for r in normalized if r["med_taken"] is not None]
    if observed_med_rows:
        med_taken_count = sum(1 for r in observed_med_rows if r["med_taken"] is True)
        medication_adherence_pct: float | None = round(
            (med_taken_count / len(observed_med_rows)) * 100.0, 1
        )
    else:
        medication_adherence_pct = None

    # 실제 달력 날짜 차이((d2 - d1).days == 1) 기준 연속 복약 누락일 계산
    max_missed_streak = 0
    current_streak = 0
    prev_missed_date: date | None = None
    for r in normalized:
        if r["med_taken"] is False:
            cur_date = r["parsed_date"]
            if (
                current_streak > 0
                and prev_missed_date is not None
                and cur_date is not None
            ):
                if (cur_date - prev_missed_date).days == 1:
                    current_streak += 1
                else:
                    current_streak = 1
            elif current_streak > 0 and (prev_missed_date is None or cur_date is None):
                current_streak += 1
            else:
                current_streak = 1
            prev_missed_date = cur_date
            if current_streak > max_missed_streak:
                max_missed_streak = current_streak
        else:
            current_streak = 0
            prev_missed_date = None
    recent_missed_streak = current_streak

    total_falls = sum(r["fall_incidents"] for r in normalized)
    total_wandering = sum(r["wandering_incidents"] for r in normalized)
    all_bp_values = [bp for r in normalized for bp in r["bp_values"]]
    high_bp_count = sum(1 for bp in all_bp_values if bp >= 140)
    high_bp_160_days = sum(
        1 for r in normalized if r["bp_systolic_max"] is not None and r["bp_systolic_max"] >= 160
    )
    severe_bp_emergency_count = sum(
        1 for bp in all_bp_values if bp >= 180 or bp <= 90
    )
    max_bp_systolic = max(all_bp_values) if all_bp_values else None
    min_bp_systolic = min(all_bp_values) if all_bp_values else None

    avg_mood_raw = _mean_optional([r["mood_score"] for r in normalized])
    second_mood_raw = _mean_optional([r["mood_score"] for r in second_half])
    avg_mood_score = round(avg_mood_raw, 2) if avg_mood_raw is not None else None
    second_mood_avg = round(second_mood_raw, 2) if second_mood_raw is not None else None

    # 결정론적 가중 위험 점수 산출 (0~100, 단조성 보장)
    raw_score = 0
    triggered_rules: list[dict[str, Any]] = []
    rec_equip_ids: list[str] = []
    rec_risk_tags: list[str] = []
    rec_silver_tags: list[str] = []

    if total_falls >= 2:
        raw_score += 30
        triggered_rules.append(
            {"code": "FALL_REPEATED", "points": 30, "detail": f"기간 내 낙상·미끄러짐 {total_falls}회 반복 발생"}
        )
        rec_equip_ids.extend(["safety_grab_bar", "non_slip_mat", "fall_alert_system"])
        rec_risk_tags.extend(["낙상위험", "보행불안"])
        rec_silver_tags.append("낙상위험")
    elif total_falls == 1:
        raw_score += 18
        triggered_rules.append(
            {"code": "FALL_SINGLE", "points": 18, "detail": "기간 내 낙상·미끄러짐 1회 발생"}
        )
        rec_equip_ids.extend(["non_slip_mat", "fall_alert_system"])
        rec_risk_tags.append("낙상위험")
        rec_silver_tags.append("낙상위험")

    if total_wandering >= 2:
        raw_score += 25
        triggered_rules.append(
            {"code": "WANDERING_REPEATED", "points": 25, "detail": f"기간 내 배회·야간외출 {total_wandering}회 반복 발생"}
        )
        rec_equip_ids.append("wandering_detector_gps")
        rec_risk_tags.extend(["배회", "치매"])
    elif total_wandering == 1:
        raw_score += 15
        triggered_rules.append(
            {"code": "WANDERING_SINGLE", "points": 15, "detail": "기간 내 배회·야간외출 1회 발생"}
        )
        rec_equip_ids.append("wandering_detector_gps")
        rec_risk_tags.extend(["배회", "치매"])

    if medication_adherence_pct is not None:
        if max_missed_streak >= 3:
            raw_score += 20
            triggered_rules.append(
                {
                    "code": "MED_STREAK_CRITICAL",
                    "points": 20,
                    "detail": f"연속 {max_missed_streak}일 복약 누락 (전체 복약률 {medication_adherence_pct}%)",
                }
            )
            rec_equip_ids.append("digital_pill_dispenser")
            rec_risk_tags.append("복약누락")
        elif max_missed_streak == 2 or medication_adherence_pct < 70.0:
            raw_score += 14
            triggered_rules.append(
                {
                    "code": "MED_ADHERENCE_LOW",
                    "points": 14,
                    "detail": f"복약 순응도 저하 ({medication_adherence_pct}%, 최대 연속 누락 {max_missed_streak}일)",
                }
            )
            rec_equip_ids.append("digital_pill_dispenser")
            rec_risk_tags.append("복약누락")
        elif medication_adherence_pct < 85.0:
            raw_score += 7
            triggered_rules.append(
                {
                    "code": "MED_INTERMITTENT_MISS",
                    "points": 7,
                    "detail": f"간헐적 복약 누락 발생 (복약률 {medication_adherence_pct}%)",
                }
            )
            rec_equip_ids.append("digital_pill_dispenser")
            rec_risk_tags.append("복약누락")

    if second_meal_avg is not None:
        if (meal_delta_pct is not None and meal_delta_pct <= -20.0) or second_meal_avg < 55.0:
            raw_score += 18
            delta_text = f", {meal_delta_pct:+.1f}%p" if meal_delta_pct is not None else ""
            first_text = f"전반기 {first_meal_avg:.1f}% → " if first_meal_avg is not None else ""
            triggered_rules.append(
                {
                    "code": "MEAL_SHARP_DROP",
                    "points": 18,
                    "detail": f"식사 섭취율 급감 ({first_text}후반기 {second_meal_avg:.1f}%{delta_text})",
                }
            )
            rec_risk_tags.extend(["식사저하", "영양저하"])
            rec_silver_tags.extend(["식사저하", "영양저하"])
        elif (meal_delta_pct is not None and meal_delta_pct <= -10.0) or second_meal_avg < 70.0:
            raw_score += 10
            first_text = f"전반기 {first_meal_avg:.1f}% → " if first_meal_avg is not None else ""
            triggered_rules.append(
                {
                    "code": "MEAL_MODERATE_DROP",
                    "points": 10,
                    "detail": f"식사 섭취율 저하 추세 ({first_text}후반기 {second_meal_avg:.1f}%)",
                }
            )
            rec_risk_tags.append("식사저하")
            rec_silver_tags.append("영양저하")

    if second_sleep_avg is not None:
        if (sleep_delta_hours is not None and sleep_delta_hours <= -1.5) or second_sleep_avg < 4.5:
            raw_score += 12
            delta_text = f", {sleep_delta_hours:+.2f}h" if sleep_delta_hours is not None else ""
            first_text = f"전반기 {first_sleep_avg:.1f}h → " if first_sleep_avg is not None else ""
            triggered_rules.append(
                {
                    "code": "SLEEP_SHARP_DROP",
                    "points": 12,
                    "detail": f"수면 시간 급감 ({first_text}후반기 {second_sleep_avg:.1f}h{delta_text})",
                }
            )
            rec_risk_tags.append("야간이동")
        elif (sleep_delta_hours is not None and sleep_delta_hours <= -0.8) or second_sleep_avg < 5.5:
            raw_score += 6
            delta_text = f"({sleep_delta_hours:+.2f}h)" if sleep_delta_hours is not None else f"(후반기 {second_sleep_avg:.1f}h)"
            triggered_rules.append(
                {
                    "code": "SLEEP_MODERATE_DROP",
                    "points": 6,
                    "detail": f"수면 시간 감소 추세 {delta_text}",
                }
            )

    if high_bp_160_days >= 1 or high_bp_count >= 3 or severe_bp_emergency_count >= 1:
        raw_score += 15
        triggered_rules.append(
            {
                "code": "BP_HIGH_PERSISTENT",
                "points": 15,
                "detail": (
                    f"혈압 주의·위기 수치 감지 (140mmHg 이상 {high_bp_count}회, "
                    f"160mmHg 이상 {high_bp_160_days}일, 최고 {max_bp_systolic}mmHg / 최저 {min_bp_systolic}mmHg)"
                ),
            }
        )
        rec_risk_tags.append("고혈압")
        rec_silver_tags.append("고혈압")
    elif high_bp_count >= 1:
        raw_score += 7
        triggered_rules.append(
            {
                "code": "BP_ELEVATED",
                "points": 7,
                "detail": f"수축기 혈압 140mmHg 이상 {high_bp_count}회 측정 (최고 {max_bp_systolic}mmHg)",
            }
        )
        rec_risk_tags.append("고혈압")
        rec_silver_tags.append("고혈압")

    if second_mood_avg is not None:
        if second_mood_avg <= 2.0:
            raw_score += 10
            triggered_rules.append(
                {"code": "MOOD_LOW_SEVERE", "points": 10, "detail": f"정서·기분 심각 저하 (후반기 평균 {second_mood_avg}/5.0)"}
            )
            rec_equip_ids.append("companion_ai_robot")
            rec_risk_tags.extend(["우울", "정서지원"])
        elif second_mood_avg <= 2.7:
            raw_score += 5
            triggered_rules.append(
                {"code": "MOOD_LOW_MILD", "points": 5, "detail": f"정서 저하 징후 (후반기 평균 {second_mood_avg}/5.0)"}
            )
            rec_equip_ids.append("companion_ai_robot")
            rec_risk_tags.append("우울")

    if living_alone_flag and raw_score >= 15:
        raw_score += 8
        triggered_rules.append(
            {"code": "LIVING_ALONE_AMPLIFIER", "points": 8, "detail": "독거 어르신 응급 대응 취약 가산 적용"}
        )
        rec_risk_tags.append("독거")
        if "fall_alert_system" not in rec_equip_ids:
            rec_equip_ids.append("fall_alert_system")

    # Knowledge 05 사건별 최소 위험등급 하한선(Floor) 강제 적용
    floor_score = 0
    floor_reasons: list[str] = []
    if severe_bp_emergency_count >= 1:
        floor_score = max(floor_score, 75)
        floor_reasons.append(
            f"수축기 혈압 응급 범위(≥180 또는 ≤90mmHg) 감지 → 최소 긴급개입(75점) 적용"
        )
    if total_falls >= 1:
        floor_score = max(floor_score, 50)
        floor_reasons.append(f"실제 낙상 {total_falls}회 발생 → 최소 경고(50점) 적용")
    if high_bp_160_days >= 2:
        floor_score = max(floor_score, 50)
        floor_reasons.append(f"수축기 혈압 160mmHg 이상 {high_bp_160_days}일 반복 → 최소 경고(50점) 적용")
    if total_wandering >= 1:
        floor_score = max(floor_score, 50)
        floor_reasons.append(f"배회 {total_wandering}회 발생 → 최소 경고(50점) 적용")

    if floor_score > raw_score:
        delta_floor = floor_score - raw_score
        raw_score = floor_score
        triggered_rules.append(
            {
                "code": "EVENT_MINIMUM_TIER_FLOOR",
                "points": delta_floor,
                "detail": " / ".join(floor_reasons),
            }
        )

    risk_score = min(100, raw_score)
    if risk_score >= 75:
        risk_tier = "긴급개입"
    elif risk_score >= 50:
        risk_tier = "경고"
    elif risk_score >= 25:
        risk_tier = "주의"
    else:
        risk_tier = "정상"
    urgency_sla = _KNOWLEDGE_05_SLA[risk_tier]

    # 중복 제거하면서 순서 유지
    unique_equip_ids = list(dict.fromkeys(rec_equip_ids))
    unique_risk_tags = list(dict.fromkeys(rec_risk_tags))
    unique_silver_tags = list(dict.fromkeys(rec_silver_tags))

    recommended_equipment_details = [
        {
            "item_id": eid,
            "name_ko": EQUIPMENT_BY_ID[eid].name_ko,
            "is_smart_device": EQUIPMENT_BY_ID[eid].is_smart_device,
            "mode": EQUIPMENT_BY_ID[eid].mode,
            "registered_product_available": EQUIPMENT_BY_ID[eid].registered_product_available,
        }
        for eid in unique_equip_ids
        if eid in EQUIPMENT_BY_ID
    ]

    notable_notes = [
        {"date": r["date"], "notes": r["notes"]}
        for r in normalized
        if r["notes"]
    ][-5:]

    period_str = f"{normalized[0]['date']} ~ {normalized[-1]['date']} ({n}일)"
    metrics_summary = {
        "log_days": n,
        "period": period_str,
        "first_half_meal_avg_pct": round(first_meal_avg, 1) if first_meal_avg is not None else None,
        "second_half_meal_avg_pct": round(second_meal_avg, 1) if second_meal_avg is not None else None,
        "meal_delta_pct": meal_delta_pct,
        "first_half_sleep_avg_hours": round(first_sleep_avg, 2) if first_sleep_avg is not None else None,
        "second_half_sleep_avg_hours": round(second_sleep_avg, 2) if second_sleep_avg is not None else None,
        "sleep_delta_hours": sleep_delta_hours,
        "medication_adherence_pct": medication_adherence_pct,
        "consecutive_missed_med_days": max_missed_streak,
        "recent_consecutive_missed_med_days": recent_missed_streak,
        "total_falls": total_falls,
        "total_wandering": total_wandering,
        "high_bp_count": high_bp_count,
        "high_bp_160_days": high_bp_160_days,
        "max_bp_systolic": max_bp_systolic,
        "min_bp_systolic": min_bp_systolic,
        "avg_mood_score": avg_mood_score,
        "second_half_mood_avg": second_mood_avg,
    }

    key_changes = [r["detail"] for r in triggered_rules] or [
        "관찰된 식사·복약·수면·정서 지표가 안정적인 범위를 유지하고 있습니다."
    ]

    matched_pillars = sorted(
        {
            svc["pillar"]
            for svc in _match_local_services(
                _expand_tags(unique_risk_tags + ([risk_tier] if risk_tier == "긴급개입" else []))
            )
        }
    )

    guardian_notice_data = {
        "title": f"[{risk_tier}] {senior_name} 돌봄 알림장 ({period_str})",
        "risk_tier": risk_tier,
        "urgency_sla": urgency_sla,
        "key_changes": key_changes,
        "notable_caregiver_notes": notable_notes,
        "recommended_smart_equipment": [d["name_ko"] for d in recommended_equipment_details],
        "recommended_silver_commerce_tags": unique_silver_tags,
        "guardian_action_guide": (
            f"{urgency_sla} 일정에 맞춰 담당 요양기관·지자체 통합돌봄 창구와 즉시 연락하고, "
            "추천 스마트 복지용구 급여 매칭을 진행해 주세요."
            if risk_score >= 50
            else "현재 돌봄 루틴을 유지하며 다음 정기 방문 시 경미한 변화 항목을 함께 확인해 주세요."
        ),
    }

    municipality_monitoring_report_data = {
        "legal_basis": "2026.3.27 시행 돌봄통합지원법 3개월 주기 통합돌봄 모니터링",
        "senior_name": senior_name,
        "grade": norm_grade,
        "living_alone": living_alone_flag,
        "monitoring_period": period_str,
        "risk_score": risk_score,
        "risk_tier": risk_tier,
        "urgency_sla": urgency_sla,
        "quantitative_indicators": metrics_summary,
        "triggered_rules": triggered_rules,
        "recommended_integrated_care_pillars": matched_pillars,
        "follow_up_equipment_ids": unique_equip_ids,
        "follow_up_risk_tags": unique_risk_tags,
    }

    return {
        "senior_name": senior_name,
        "grade": norm_grade,
        "living_alone": living_alone_flag,
        "risk_score": risk_score,
        "risk_tier": risk_tier,
        "urgency_sla": urgency_sla,
        "metrics": metrics_summary,
        "triggered_rules": triggered_rules,
        "recommended_equipment_ids": unique_equip_ids,
        "recommended_equipment_details": recommended_equipment_details,
        "recommended_risk_tags": unique_risk_tags,
        "guardian_notice_data": guardian_notice_data,
        "municipality_monitoring_report_data": municipality_monitoring_report_data,
    }


# ---------------------------------------------------------------------------
# Engine 4: 지자체·재가센터 다수 어르신 일괄 우선순위 트리아지 엔진
# ---------------------------------------------------------------------------

_TRIAGE_TIER_ORDER: dict[str, int] = {
    "긴급개입(당일즉시)": 0,
    "우선방문(48시간내)": 1,
    "한도소멸임박_매칭대상(30일내)": 2,
    "정기관리": 3,
}

_TRIAGE_TIER_SLA: dict[str, tuple[str, int]] = {
    "긴급개입(당일즉시)": (_KNOWLEDGE_05_SLA["긴급개입"], 1),
    "우선방문(48시간내)": (_KNOWLEDGE_05_SLA["경고"], 2),
    "한도소멸임박_매칭대상(30일내)": (_KNOWLEDGE_05_SLA["주의"], 7),
    "정기관리": (_KNOWLEDGE_05_SLA["정상"], 90),
}


def _estimate_case_equipment_opportunity(
    remaining_cap_krw: int,
    copay_rate: float,
    risk_factors: list[str],
    days_until_cap_expiry: int,
) -> tuple[int, int, int, list[str]]:
    """케이스별 잔여 복지용구 한도 기준 현실적 커머스 전환 매출과 본인부담금을 결정론적으로 산출한다."""
    if remaining_cap_krw < 30_000:
        return 0, 0, 0, []

    expanded = _expand_tags(risk_factors)
    if not expanded:
        # 위험 요인 미입력 시 한도 소진 목적의 임의 품목 산정 금지
        return 0, 0, 0, []

    remaining_months = max(1, min(12, math.ceil(days_until_cap_expiry / 30)))

    # 우선순위 정렬 후 탐욕적 결정론 배정 (100건 배치 < 5ms 보장)
    candidates: list[tuple[int, int, str, int]] = []
    for item in EQUIPMENT_CATALOG_2026:
        if not item.registered_product_available:
            continue
        matched_cnt = sum(1 for tag in item.risk_tags if tag in expanded)
        if matched_cnt == 0:
            continue
        if item.mode == "purchase":
            assert item.purchase_price_krw is not None
            cost = item.purchase_price_krw
        elif item.mode == "rental":
            assert item.monthly_rental_krw is not None
            cost = item.monthly_rental_krw * remaining_months
        else:
            assert item.purchase_price_krw is not None and item.monthly_rental_krw is not None
            cost = min(item.purchase_price_krw, item.monthly_rental_krw * remaining_months)
        if cost <= remaining_cap_krw:
            priority = item.base_clinical_utility + matched_cnt * 45 + (25 if item.is_smart_device else 0)
            candidates.append((priority, -cost, item.item_id, cost))

    if not candidates:
        return 0, 0, 0, []

    candidates.sort(key=lambda x: (-x[0], x[1], x[2]))

    used = 0
    total_subsidy = 0
    total_copay = 0
    chosen_names: list[str] = []
    used_exclusive: set[str] = set()

    for _, _, item_id, cost in candidates:
        if used + cost > remaining_cap_krw:
            continue
        if any(item_id in grp and (grp & used_exclusive) for grp in _MUTUALLY_EXCLUSIVE_GROUPS):
            continue
        item = EQUIPMENT_BY_ID[item_id]
        applied_rate = _effective_item_copay_rate(item, copay_rate)
        sub, cop = _calc_subsidy_and_copay(cost, applied_rate)
        used += cost
        total_subsidy += sub
        total_copay += cop
        used_exclusive.add(item_id)
        chosen_names.append(item.name_ko)

    return used, total_subsidy, total_copay, chosen_names


def triage_municipality_caseload(
    cases: list[dict[str, Any]] | str,
    max_daily_visits: int = 4,
) -> dict[str, Any]:
    """지자체·재가기관 다수 어르신(1~100명)의 임상 위험도·방문공백·한도소멸 임박도를 일괄 우선순위화한다."""
    parsed_cases = _parse_object_list(cases, "cases")
    if not (1 <= len(parsed_cases) <= 100):
        raise ValueError(f"대상자 수(cases)는 1명 이상 100명 이하여야 합니다. 입력: {len(parsed_cases)}명")
    if max_daily_visits < 1 or max_daily_visits > 20:
        raise ValueError("일일 최대 방문 건수(max_daily_visits)는 1~20 사이여야 합니다.")

    evaluated: list[dict[str, Any]] = []
    tier_counts: dict[str, int] = {k: 0 for k in _TRIAGE_TIER_ORDER}
    total_expiring_benefit_at_risk_krw = 0
    estimated_commerce_revenue_opportunity_krw = 0
    estimated_nhis_subsidy_total_krw = 0
    estimated_senior_copay_total_krw = 0

    for idx, raw in enumerate(parsed_cases):
        case_id = str(raw.get("case_id", raw.get("id", f"CASE-{idx + 1:03d}")))
        senior_name = str(raw.get("senior_name", raw.get("name", f"어르신{idx + 1}")))
        norm_grade = normalize_grade(str(raw.get("grade", "4등급")))
        norm_copay_tier = normalize_copay_tier(str(raw.get("copay_tier", "일반")))
        copay_rate = COPAY_RATES[norm_copay_tier]
        living_alone = bool(_parse_bool(raw.get("living_alone", False), f"cases[{idx}].living_alone"))
        district = str(raw.get("district", raw.get("dong", ""))).strip()
        risk_factors = _parse_string_list(raw.get("risk_factors"), f"cases[{idx}].risk_factors")

        # 임상 위험 점수 산출
        if "clinical_risk_score" in raw or "risk_score" in raw:
            clinical_risk_score = max(
                0.0,
                min(100.0, float(raw.get("clinical_risk_score", raw.get("risk_score", 0)))),
            )
        else:
            falls = max(0, int(raw.get("recent_falls", 0)))
            wandering = max(0, int(raw.get("recent_wandering", 0)))
            missed_meds = max(0, int(raw.get("missed_med_days", 0)))
            derived = falls * 25 + wandering * 25 + missed_meds * 8 + (12 if living_alone else 0)
            clinical_risk_score = float(min(100, derived))

        days_since_last_visit = max(0, int(raw.get("days_since_last_visit", 0)))
        if "remaining_equipment_cap_krw" in raw and raw["remaining_equipment_cap_krw"] is not None:
            rem_cap_krw = max(0, min(ANNUAL_EQUIPMENT_CAP_KRW, int(raw["remaining_equipment_cap_krw"])))
        elif "used_equipment_amount_krw" in raw and raw["used_equipment_amount_krw"] is not None:
            rem_cap_krw = max(0, ANNUAL_EQUIPMENT_CAP_KRW - int(raw["used_equipment_amount_krw"]))
        else:
            rem_cap_krw = ANNUAL_EQUIPMENT_CAP_KRW

        days_until_cap_expiry = max(0, int(raw.get("days_until_cap_expiry", 180)))

        # 방문 공백 점수 (돌봄통합지원법 3개월 모니터링 기준)
        if days_since_last_visit >= 90:
            visit_gap_score = 100.0
        elif days_since_last_visit >= 60:
            visit_gap_score = 75.0
        elif days_since_last_visit >= 30:
            visit_gap_score = 45.0
        elif days_since_last_visit >= 14:
            visit_gap_score = 20.0
        else:
            visit_gap_score = 0.0

        # 복지용구 한도 소멸 임박 점수
        is_expiring_soon = rem_cap_krw >= 100_000 and days_until_cap_expiry <= 60
        if rem_cap_krw >= 100_000 and days_until_cap_expiry <= 30:
            expiring_urgency_score = 100.0 if rem_cap_krw >= 500_000 else 80.0
        elif rem_cap_krw >= 100_000 and days_until_cap_expiry <= 60:
            expiring_urgency_score = 70.0 if rem_cap_krw >= 500_000 else 50.0
        elif rem_cap_krw >= 300_000 and days_until_cap_expiry <= 90:
            expiring_urgency_score = 30.0
        else:
            expiring_urgency_score = 0.0

        composite_priority_score = round(
            clinical_risk_score * 0.55 + visit_gap_score * 0.25 + expiring_urgency_score * 0.20,
            1,
        )

        # 4단계 트리아지 분류 (Knowledge 05 SLA 정렬)
        if clinical_risk_score >= 75 or (clinical_risk_score >= 65 and living_alone):
            triage_tier = "긴급개입(당일즉시)"
        elif clinical_risk_score >= 50 or days_since_last_visit >= 60:
            triage_tier = "우선방문(48시간내)"
        elif is_expiring_soon:
            triage_tier = "한도소멸임박_매칭대상(30일내)"
        else:
            triage_tier = "정기관리"

        urgency_sla, sla_deadline_days = _TRIAGE_TIER_SLA[triage_tier]
        tier_counts[triage_tier] += 1

        # 소멸 임박 혜택 및 커머스 전환 기회 산출
        expiring_at_risk_krw = rem_cap_krw if is_expiring_soon else 0
        total_expiring_benefit_at_risk_krw += expiring_at_risk_krw

        if is_expiring_soon or triage_tier in {"긴급개입(당일즉시)", "우선방문(48시간내)"}:
            rev_krw, sub_krw, cop_krw, matched_names = _estimate_case_equipment_opportunity(
                remaining_cap_krw=rem_cap_krw,
                copay_rate=copay_rate,
                risk_factors=risk_factors,
                days_until_cap_expiry=days_until_cap_expiry,
            )
        else:
            rev_krw, sub_krw, cop_krw, matched_names = 0, 0, 0, []

        estimated_commerce_revenue_opportunity_krw += rev_krw
        estimated_nhis_subsidy_total_krw += sub_krw
        estimated_senior_copay_total_krw += cop_krw

        evaluated.append(
            {
                "case_id": case_id,
                "senior_name": senior_name,
                "district": district,
                "grade": norm_grade,
                "copay_tier": norm_copay_tier,
                "living_alone": living_alone,
                "triage_tier": triage_tier,
                "urgency_sla": urgency_sla,
                "sla_deadline_days": sla_deadline_days,
                "assigned_day": None,
                "sla_breached": False,
                "composite_priority_score": composite_priority_score,
                "clinical_risk_score": round(clinical_risk_score, 1),
                "visit_gap_score": visit_gap_score,
                "expiring_urgency_score": expiring_urgency_score,
                "days_since_last_visit": days_since_last_visit,
                "remaining_equipment_cap_krw": rem_cap_krw,
                "days_until_cap_expiry": days_until_cap_expiry,
                "expiring_benefit_at_risk_krw": expiring_at_risk_krw,
                "estimated_commerce_revenue_krw": rev_krw,
                "estimated_nhis_subsidy_krw": sub_krw,
                "estimated_senior_copay_krw": cop_krw,
                "suggested_equipment_preview": matched_names[:3],
            }
        )

    # 엄격한 결정론적 정렬: 트리아지 등급 -> 복합 점수 내림차순 -> 임상 위험 -> 소멸임박 잔여한도 -> case_id
    evaluated.sort(
        key=lambda c: (
            _TRIAGE_TIER_ORDER[c["triage_tier"]],
            -c["composite_priority_score"],
            -c["clinical_risk_score"],
            -c["remaining_equipment_cap_krw"],
            c["days_until_cap_expiry"],
            c["case_id"],
        )
    )

    for rank, item in enumerate(evaluated, start=1):
        item["priority_rank"] = rank

    # 주간 방문 스케줄 생성 (Day 1~5, 일일 max_daily_visits 기준) + 수용량 초과·SLA 위반 가시화
    day_labels = [
        "Day 1 (긴급·당일즉시)",
        "Day 2 (48시간내 대면)",
        "Day 3 (금주 우선)",
        "Day 4 (금주·한도매칭)",
        "Day 5 (한도매칭·점검)",
    ]
    weekly_capacity = max_daily_visits * 5
    weekly_visit_schedule: list[dict[str, Any]] = []
    actionable = [c for c in evaluated if c["triage_tier"] != "정기관리"]

    for day_idx, label in enumerate(day_labels):
        day_num = day_idx + 1
        start = day_idx * max_daily_visits
        batch = actionable[start : start + max_daily_visits]
        if not batch:
            continue
        for c in batch:
            c["assigned_day"] = day_num
            c["sla_breached"] = day_num > c["sla_deadline_days"]
        weekly_visit_schedule.append(
            {
                "day_number": day_num,
                "day_slot": label,
                "visit_count": len(batch),
                "cases": [
                    {
                        "case_id": c["case_id"],
                        "senior_name": c["senior_name"],
                        "triage_tier": c["triage_tier"],
                        "urgency_sla": c["urgency_sla"],
                        "sla_deadline_days": c["sla_deadline_days"],
                        "assigned_day": day_num,
                        "sla_breached": c["sla_breached"],
                        "composite_priority_score": c["composite_priority_score"],
                    }
                    for c in batch
                ],
            }
        )

    unassigned_cases: list[dict[str, Any]] = []
    for c in actionable[weekly_capacity:]:
        c["assigned_day"] = None
        c["sla_breached"] = True
        unassigned_cases.append(
            {
                "case_id": c["case_id"],
                "senior_name": c["senior_name"],
                "triage_tier": c["triage_tier"],
                "urgency_sla": c["urgency_sla"],
                "sla_deadline_days": c["sla_deadline_days"],
                "reason": f"주간 최대 방문 수용량({weekly_capacity}건) 초과로 미배정 — 추가 인력 배정 또는 당일 유선 연락 필요",
            }
        )

    sla_breach_cases = [
        {
            "case_id": c["case_id"],
            "senior_name": c["senior_name"],
            "triage_tier": c["triage_tier"],
            "urgency_sla": c["urgency_sla"],
            "sla_deadline_days": c["sla_deadline_days"],
            "assigned_day": c["assigned_day"],
        }
        for c in actionable
        if c["sla_breached"]
    ]

    if unassigned_cases or sla_breach_cases:
        capacity_overflow_warning: str | None = (
            f"방문 수용량 초과 경고: 일일 최대 {max_daily_visits}건(주간 {weekly_capacity}건) 기준 "
            f"미배정 {len(unassigned_cases)}건, SLA 기한 초과 {len(sla_breach_cases)}건이 발생했습니다. "
            "긴급·우선 대상자는 당일 유선 비상연락 및 추가 전담 인력 배정이 필요합니다."
        )
    else:
        capacity_overflow_warning = None

    return {
        "total_cases": len(evaluated),
        "weekly_visit_capacity": weekly_capacity,
        "tier_counts": tier_counts,
        "total_expiring_benefit_at_risk_krw": total_expiring_benefit_at_risk_krw,
        "estimated_commerce_revenue_opportunity_krw": estimated_commerce_revenue_opportunity_krw,
        "estimated_nhis_subsidy_total_krw": estimated_nhis_subsidy_total_krw,
        "estimated_senior_copay_total_krw": estimated_senior_copay_total_krw,
        "prioritized_cases": evaluated,
        "weekly_visit_schedule": weekly_visit_schedule,
        "unassigned_cases": unassigned_cases,
        "sla_breach_cases": sla_breach_cases,
        "capacity_overflow_warning": capacity_overflow_warning,
    }


# ---------------------------------------------------------------------------
# Engine 5: 재가급여·복지용구 청구 법정 규정 및 과다지출 감사 게이트 엔진
# ---------------------------------------------------------------------------

def audit_care_and_equipment_claim(
    grade: str,
    copay_tier: str,
    planned_home_care_schedule: dict[str, Any] | str | None = None,
    planned_home_care_cost_krw: int | None = None,
    used_equipment_amount_krw: int = 0,
    planned_equipment_items: list[dict[str, Any]] | str | None = None,
    prior_purchases: list[dict[str, Any]] | str | None = None,
    remaining_months_in_year: int = 12,
    weeks_per_month: int = 4,
    apply_day_night_additional_cap: bool = False,
) -> dict[str, Any]:
    """2026년 장기요양 재가급여·복지용구 청구안의 법정 위반 및 과다 본인부담 위험을 사전 차단한다."""
    norm_grade = normalize_grade(grade)
    norm_copay_tier = normalize_copay_tier(copay_tier)
    copay_rate = COPAY_RATES[norm_copay_tier]
    base_monthly_cap_krw = GRADE_MONTHLY_CAP_2026[norm_grade]

    if used_equipment_amount_krw < 0:
        raise ValueError("기사용 복지용구 금액(used_equipment_amount_krw)은 0 이상이어야 합니다.")
    if not (1 <= remaining_months_in_year <= 12):
        raise ValueError("연간 잔여 개월 수(remaining_months_in_year)는 1~12 사이여야 합니다.")
    if not (1 <= weeks_per_month <= 5):
        raise ValueError("월 기준 주 수(weeks_per_month)는 1~5 사이여야 합니다.")
    if planned_home_care_cost_krw is not None and planned_home_care_cost_krw < 0:
        raise ValueError("월 재가급여 청구액은 0 이상이어야 합니다.")

    parsed_home_care = _parse_dict(planned_home_care_schedule, "planned_home_care_schedule")
    parsed_equipment = _parse_object_list(planned_equipment_items, "planned_equipment_items")
    parsed_priors = _parse_object_list(prior_purchases, "prior_purchases")

    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    review_required_findings: list[dict[str, Any]] = []

    # 1. 월 재가급여 자격 및 한도 초과 검사
    home_care_cost_krw = 0
    home_care_detail: dict[str, Any] | None = None
    effective_monthly_cap_krw = base_monthly_cap_krw
    additional_cap_eligible = False
    additional_cap_rate = 0.0
    effective_cap_if_additional_applied_krw = base_monthly_cap_krw
    additional_cap_applied = False
    additional_cap_conditions: list[str] = []
    ineligible_home_care_cost_krw = 0

    if parsed_home_care is not None:
        home_care_detail = _evaluate_requested_schedule(
            grade=norm_grade,
            copay_rate=copay_rate,
            monthly_cap_krw=base_monthly_cap_krw,
            schedule=parsed_home_care,
            weeks_per_month=weeks_per_month,
            apply_day_night_additional_cap=apply_day_night_additional_cap,
        )
        home_care_cost_krw = home_care_detail["monthly_total_cost_krw"]
        effective_monthly_cap_krw = home_care_detail["effective_monthly_cap_krw"]
        additional_cap_eligible = home_care_detail["additional_cap_eligible"]
        additional_cap_rate = home_care_detail["additional_cap_rate"]
        effective_cap_if_additional_applied_krw = home_care_detail[
            "effective_cap_if_additional_applied_krw"
        ]
        additional_cap_applied = home_care_detail["additional_cap_applied"]
        additional_cap_conditions = home_care_detail["additional_cap_conditions"]

        # 일정과 직접 입력 총액이 동시에 전달되어 불일치할 경우 즉시 차단
        if (
            planned_home_care_cost_krw is not None
            and planned_home_care_cost_krw != home_care_cost_krw
        ):
            violations.append(
                {
                    "code": "HOME_CARE_COST_SCHEDULE_MISMATCH",
                    "severity": "CRITICAL",
                    "category": "재가급여 일정·총액 불일치",
                    "overpayment_krw": abs(planned_home_care_cost_krw - home_care_cost_krw),
                    "message": (
                        f"전달된 재가급여 일정 계산액({home_care_cost_krw:,}원)과 "
                        f"직접 입력 청구액({planned_home_care_cost_krw:,}원)이 일치하지 않습니다."
                    ),
                }
            )

        # 등급별 불가 서비스 차단 (예: 인지지원등급 일반 방문요양)
        for inelig in home_care_detail["ineligible_services"]:
            ineligible_home_care_cost_krw += inelig["monthly_cost_krw"]
            violations.append(
                {
                    "code": "INELIGIBLE_SERVICE_FOR_GRADE",
                    "severity": "CRITICAL",
                    "category": "등급별 급여 자격 위반",
                    "service": inelig["service"],
                    "overpayment_krw": inelig["monthly_cost_krw"],
                    "message": inelig["reason"],
                }
            )
    elif planned_home_care_cost_krw is not None:
        home_care_cost_krw = planned_home_care_cost_krw

    valid_home_care_cost_krw = max(0, home_care_cost_krw - ineligible_home_care_cost_krw)
    home_care_excess_krw = max(0, valid_home_care_cost_krw - effective_monthly_cap_krw)
    excess_if_additional_cap_applied_krw = max(
        0, valid_home_care_cost_krw - effective_cap_if_additional_applied_krw
    )
    if home_care_excess_krw > 0:
        add_note = (
            f" (단, 주야간보호 월 15일·8시간 이상 추가한도 {effective_cap_if_additional_applied_krw:,}원 적용 요건 충족 시 초과액 {excess_if_additional_cap_applied_krw:,}원)"
            if additional_cap_eligible and not additional_cap_applied
            else ""
        )
        violations.append(
            {
                "code": "HOME_CARE_CAP_EXCEEDED",
                "severity": "CRITICAL",
                "category": "재가급여 월 한도 초과",
                "overpayment_krw": home_care_excess_krw,
                "message": (
                    f"{norm_grade} 2026년 월 재가급여 한도({effective_monthly_cap_krw:,}원)를 "
                    f"{home_care_excess_krw:,}원 초과했습니다(청구액 {valid_home_care_cost_krw:,}원). "
                    f"초과분 전액(100%) 본인부담 페널티가 발생합니다.{add_note}"
                ),
            }
        )

    # 2. 복지용구 개별 품목 규정 검사
    prior_by_id, _, _ = _extract_prior_usage(parsed_priors)
    planned_equipment_total_krw = 0
    planned_qty_counter: dict[str, int] = {}
    pilot_region_confirmation_required = False
    audited_equipment_lines: list[dict[str, Any]] = []

    for idx, req in enumerate(parsed_equipment):
        raw_ref = req.get("item_id") or req.get("item") or req.get("name_ko") or req.get("name") or ""
        item = find_equipment_item(str(raw_ref))
        if item is None:
            unknown_amt = max(0, int(req.get("amount_krw", 0)))
            violations.append(
                {
                    "code": "UNKNOWN_EQUIPMENT_ITEM",
                    "severity": "CRITICAL",
                    "category": "미등록 복지용구 품목",
                    "overpayment_krw": unknown_amt,
                    "message": f"청구 품목[{idx}] '{raw_ref}'는 2026년 공단 급여 복지용구 카탈로그에 등록되지 않았습니다.",
                }
            )
            audited_equipment_lines.append(
                {
                    "orig_cost": unknown_amt,
                    "disallowed_cost": unknown_amt,
                    "optimal_allowed_cost": 0,
                    "applied_rate": copay_rate,
                }
            )
            continue

        req_mode_raw = str(req.get("mode", "purchase")).strip().lower()
        if req_mode_raw in {"구입", "구매", "purchase", "buy"}:
            req_mode = "purchase"
        elif req_mode_raw in {"대여", "렌탈", "rental", "rent"}:
            req_mode = "rental"
        else:
            req_mode = req_mode_raw

        qty = int(req.get("qty", req.get("quantity", 1)))
        if qty < 1:
            raise ValueError(f"planned_equipment_items[{idx}].qty는 1 이상이어야 합니다: {qty}")
        months = int(req.get("months", remaining_months_in_year))
        if months < 1:
            raise ValueError(f"planned_equipment_items[{idx}].months는 1 이상이어야 합니다: {months}")

        # 품목별 예상 금액 계산
        if req_mode == "purchase":
            unit_cost = item.purchase_price_krw if item.purchase_price_krw is not None else (
                (item.monthly_rental_krw or 0) * months
            )
            line_cost = unit_cost * qty
        elif req_mode == "rental":
            unit_cost = (item.monthly_rental_krw * months) if item.monthly_rental_krw is not None else (
                item.purchase_price_krw or 0
            )
            line_cost = unit_cost * qty
        else:
            unit_cost = item.purchase_price_krw or ((item.monthly_rental_krw or 0) * months)
            line_cost = unit_cost * qty

        planned_equipment_total_krw += line_cost
        line_disallowed_cost = 0
        line_already_blocked = False
        applied_rate = _effective_item_copay_rate(item, copay_rate)

        # (0) 공단 등록 시판 제품 유무 확인 (등록 제품 0건 품목은 PASS 보류 -> REVIEW_REQUIRED)
        if not item.registered_product_available:
            finding = {
                "code": "UNREGISTERED_PRODUCT_CONFIRMATION_REQUIRED",
                "severity": "REVIEW_REQUIRED",
                "category": "공단 등록 시판 제품 확인 필요",
                "item_id": item.item_id,
                "name_ko": item.name_ko,
                "overpayment_krw": 0,
                "message": (
                    f"{item.name_ko}: 고시 품목이나 공단 등록 시판 제품 유무 사전 확인이 필요합니다 "
                    "(2026.09 공단 제품목록 기준 등록 제품 0건). 제품코드 확인 전까지 자동 PASS를 보류합니다."
                ),
            }
            review_required_findings.append(finding)
            violations.append(finding)

        # (0-b) 예비급여 시범사업 30% 본인부담 및 12개 시군구 확인 안내
        if item.is_pilot_benefit:
            pilot_region_confirmation_required = True
            _, pilot_copay_krw = _calc_subsidy_and_copay(line_cost, applied_rate)
            pilot_warn = {
                "code": "PILOT_BENEFIT_REGION_CONFIRMATION",
                "severity": "WARNING",
                "category": "예비급여 시범사업 본인부담률(30%)·지역 확인",
                "item_id": item.item_id,
                "name_ko": item.name_ko,
                "applied_copay_rate": applied_rate,
                "estimated_copay_krw": pilot_copay_krw,
                "overpayment_krw": 0,
                "potential_savings_krw": 0,
                "message": (
                    f"{item.name_ko}: 예비급여 시범사업 품목으로 본인부담률 {int(round(applied_rate * 100))}% "
                    f"(예상 본인부담 {pilot_copay_krw:,}원)가 적용됩니다. "
                    f"{PILOT_BENEFIT_REGION_NOTICE}"
                ),
            }
            warnings.append(pilot_warn)

        # (a) 구입/대여 모드 오류 검사
        if req_mode not in {"purchase", "rental"} or (item.mode != "both" and req_mode != item.mode):
            expected_ko = "구입" if item.mode == "purchase" else "대여"
            req_ko = "구입" if req_mode == "purchase" else ("대여" if req_mode == "rental" else req_mode)
            violations.append(
                {
                    "code": "INVALID_EQUIPMENT_MODE",
                    "severity": "CRITICAL",
                    "category": "구입·대여 품목 구분 오류",
                    "item_id": item.item_id,
                    "name_ko": item.name_ko,
                    "overpayment_krw": line_cost,
                    "message": (
                        f"{item.name_ko}은(는) {expected_ko} 전용 품목이나 '{req_ko}'로 청구되어 "
                        f"공단 급여 심사에서 삭감·반려됩니다."
                    ),
                }
            )
            line_disallowed_cost = line_cost
            line_already_blocked = True

        # (b) 내구연한 중복 급여 검사
        prior_records = prior_by_id.get(item.item_id, [])
        if item.durable_years is not None:
            active_prior = [r for r in prior_records if r["years_ago"] < item.durable_years]
            active_prior_qty = sum(r["qty"] for r in active_prior)
            cumulative_planned_qty = planned_qty_counter.get(item.item_id, 0) + qty
            if active_prior_qty + cumulative_planned_qty > item.annual_qty_limit:
                latest = min(active_prior, key=lambda r: r["years_ago"]) if active_prior else None
                if latest is not None:
                    elapsed = latest["years_ago"]
                    rem_y = round(item.durable_years - elapsed, 1)
                    detail_msg = (
                        f"{item.name_ko}: 내구연한 {item.durable_years}년 중 "
                        f"{_format_years(elapsed)}년 경과({_format_years(rem_y)}년 잔여) 상태에서 "
                        f"중복 급여 청구({active_prior_qty + cumulative_planned_qty}/{item.annual_qty_limit}개) 불가."
                    )
                    code = "DURABLE_LIFE_DUPLICATE"
                    cat = "내구연한 중복 급여 위반"
                else:
                    detail_msg = (
                        f"{item.name_ko}: 허용 수량 한도({item.annual_qty_limit}개)를 초과한 "
                        f"{cumulative_planned_qty}개 동시 청구 불가."
                    )
                    code = "ANNUAL_QTY_LIMIT_EXCEEDED"
                    cat = "연간 수량 한도 초과"
                excess_units = (active_prior_qty + cumulative_planned_qty) - max(
                    item.annual_qty_limit, active_prior_qty + planned_qty_counter.get(item.item_id, 0)
                )
                ov_krw = max(0, excess_units) * unit_cost
                violations.append(
                    {
                        "code": code,
                        "severity": "CRITICAL",
                        "category": cat,
                        "item_id": item.item_id,
                        "name_ko": item.name_ko,
                        "overpayment_krw": ov_krw,
                        "message": detail_msg,
                    }
                )
                if not line_already_blocked:
                    line_disallowed_cost = max(line_disallowed_cost, ov_krw)
                    line_already_blocked = line_disallowed_cost >= line_cost
        else:
            # 내구연한 없는 소모성 품목: 연간 수량 한도 검사
            used_this_year = sum(r["qty_this_year"] for r in prior_records)
            prev_planned = planned_qty_counter.get(item.item_id, 0)
            new_total_qty = used_this_year + prev_planned + qty
            if new_total_qty > item.annual_qty_limit:
                excess_units = new_total_qty - max(item.annual_qty_limit, used_this_year + prev_planned)
                ov_krw = max(0, excess_units) * unit_cost
                violations.append(
                    {
                        "code": "ANNUAL_QTY_LIMIT_EXCEEDED",
                        "severity": "CRITICAL",
                        "category": "연간 수량 한도 초과",
                        "item_id": item.item_id,
                        "name_ko": item.name_ko,
                        "overpayment_krw": ov_krw,
                        "message": (
                            f"{item.name_ko}: 연간 수량 한도 {item.annual_qty_limit}개를 "
                            f"{new_total_qty - item.annual_qty_limit}개 초과했습니다"
                            f"(기사용 {used_this_year}개 + 청구 {prev_planned + qty}개)."
                        ),
                    }
                )
                if not line_already_blocked:
                    line_disallowed_cost = max(line_disallowed_cost, ov_krw)

        planned_qty_counter[item.item_id] = planned_qty_counter.get(item.item_id, 0) + qty

        # (c) 겸용(both) 품목 구입 vs 대여 손익분기 비최적 경고 검사
        allowed_cost = max(0, line_cost - line_disallowed_cost)
        optimal_allowed_cost = allowed_cost
        if item.mode == "both" and req_mode in {"purchase", "rental"}:
            assert item.purchase_price_krw is not None and item.monthly_rental_krw is not None
            purchase_total = item.purchase_price_krw * qty
            rental_total = item.monthly_rental_krw * months * qty
            allowed_ratio = (allowed_cost / line_cost) if line_cost > 0 else 0.0
            optimal_allowed_cost = int(round(min(purchase_total, rental_total) * allowed_ratio))
            if req_mode == "purchase" and rental_total < purchase_total:
                diff = purchase_total - rental_total
                warning_entry = {
                    "code": "SUBOPTIMAL_DUAL_MODE",
                    "severity": "WARNING",
                    "category": "겸용 품목 비최적 방식 선택",
                    "item_id": item.item_id,
                    "name_ko": item.name_ko,
                    "overpayment_krw": diff,
                    "potential_savings_krw": diff,
                    "message": (
                        f"{item.name_ko}: 잔여 {months}개월 기준 대여({rental_total:,}원)가 "
                        f"구입({purchase_total:,}원)보다 {diff:,}원 유리합니다."
                    ),
                }
                warnings.append(warning_entry)
                violations.append(warning_entry)
            elif req_mode == "rental" and purchase_total < rental_total:
                diff = rental_total - purchase_total
                warning_entry = {
                    "code": "SUBOPTIMAL_DUAL_MODE",
                    "severity": "WARNING",
                    "category": "겸용 품목 비최적 방식 선택",
                    "item_id": item.item_id,
                    "name_ko": item.name_ko,
                    "overpayment_krw": diff,
                    "potential_savings_krw": diff,
                    "message": (
                        f"{item.name_ko}: 잔여 {months}개월 기준 구입({purchase_total:,}원)이 "
                        f"대여({rental_total:,}원)보다 {diff:,}원 유리합니다."
                    ),
                }
                warnings.append(warning_entry)
                violations.append(warning_entry)

        audited_equipment_lines.append(
            {
                "item_id": item.item_id,
                "name_ko": item.name_ko,
                "is_pilot_benefit": item.is_pilot_benefit,
                "applied_rate": applied_rate,
                "orig_cost": line_cost,
                "disallowed_cost": line_disallowed_cost,
                "allowed_cost": allowed_cost,
                "optimal_allowed_cost": optimal_allowed_cost,
            }
        )

    # 3. 연간 160만원 복지용구 한도 초과 검사
    projected_equipment_total_krw = used_equipment_amount_krw + planned_equipment_total_krw
    equipment_cap_excess_krw = max(0, projected_equipment_total_krw - ANNUAL_EQUIPMENT_CAP_KRW)
    if equipment_cap_excess_krw > 0:
        violations.append(
            {
                "code": "EQUIPMENT_ANNUAL_CAP_EXCEEDED",
                "severity": "CRITICAL",
                "category": "연간 복지용구 160만원 한도 초과",
                "overpayment_krw": equipment_cap_excess_krw,
                "message": (
                    f"연간 복지용구 급여 한도({ANNUAL_EQUIPMENT_CAP_KRW:,}원)를 "
                    f"{equipment_cap_excess_krw:,}원 초과합니다"
                    f"(기사용 {used_equipment_amount_krw:,}원 + 신규 청구 {planned_equipment_total_krw:,}원). "
                    f"초과분 전액(100%) 본인부담 처리됩니다."
                ),
            }
        )

    # 4. 원안 최종 본인부담금 vs 수정안 최종 본인부담금 차액 1회 산출 (중복 계상 원천 차단)
    _, valid_hc_copay = _calc_subsidy_and_copay(
        min(valid_home_care_cost_krw, effective_monthly_cap_krw), copay_rate
    )
    original_home_care_oop_krw = (
        valid_hc_copay + home_care_excess_krw + ineligible_home_care_cost_krw
    )
    corrected_home_care_oop_krw = valid_hc_copay

    rem_equip_cap_orig = max(0, ANNUAL_EQUIPMENT_CAP_KRW - used_equipment_amount_krw)
    original_equip_oop_krw = 0
    for line in audited_equipment_lines:
        original_equip_oop_krw += line["disallowed_cost"]
        allowed = line.get("allowed_cost", 0)
        within_cap = min(allowed, rem_equip_cap_orig)
        over_cap = max(0, allowed - within_cap)
        rem_equip_cap_orig -= within_cap
        _, cop = _calc_subsidy_and_copay(within_cap, line["applied_rate"])
        original_equip_oop_krw += cop + over_cap

    rem_equip_cap_corr = max(0, ANNUAL_EQUIPMENT_CAP_KRW - used_equipment_amount_krw)
    corrected_equip_oop_krw = 0
    for line in audited_equipment_lines:
        opt_allowed = line["optimal_allowed_cost"]
        within_cap = min(opt_allowed, rem_equip_cap_corr)
        rem_equip_cap_corr -= within_cap
        _, cop = _calc_subsidy_and_copay(within_cap, line["applied_rate"])
        corrected_equip_oop_krw += cop

    original_final_copay_krw = original_home_care_oop_krw + original_equip_oop_krw
    corrected_final_copay_krw = corrected_home_care_oop_krw + corrected_equip_oop_krw
    avoided_overpayment_krw = max(0, original_final_copay_krw - corrected_final_copay_krw)

    critical_violations = [v for v in violations if v["severity"] == "CRITICAL"]
    if critical_violations:
        gate_status = "BLOCK"
    elif review_required_findings:
        gate_status = "REVIEW_REQUIRED"
    else:
        gate_status = "PASS"

    suboptimal_warnings = [w for w in warnings if w["code"] == "SUBOPTIMAL_DUAL_MODE"]
    if gate_status == "BLOCK":
        summary_msg = (
            f"[차단] 법정 규정 위반 {len(critical_violations)}건이 감지되었습니다. "
            f"사전 차단으로 약 {avoided_overpayment_krw:,}원의 과다 본인부담·급여 삭감을 예방했습니다."
        )
    elif gate_status == "REVIEW_REQUIRED":
        summary_msg = (
            f"[확인 필요] 공단 등록 시판 제품 유무 확인이 필요한 품목이 {len(review_required_findings)}건 "
            "포함되어 자동 통과(PASS)를 보류합니다."
        )
    elif suboptimal_warnings:
        summary_msg = (
            f"[통과·최적화 권고] 법정 위반은 없으나 겸용 품목 방식 조정으로 "
            f"약 {avoided_overpayment_krw:,}원의 본인부담 추가 절감이 가능합니다."
        )
    else:
        summary_msg = "[통과] 2026년 장기요양 재가급여·복지용구 법정 기준을 모두 충족합니다."

    return {
        "gate_status": gate_status,
        "statutory_year": 2026,
        "grade": norm_grade,
        "copay_tier": norm_copay_tier,
        "copay_rate": copay_rate,
        "pilot_region_confirmation_required": pilot_region_confirmation_required,
        "pilot_benefit_notice": PILOT_BENEFIT_REGION_NOTICE if pilot_region_confirmation_required else None,
        "home_care_summary": {
            "base_monthly_cap_krw": base_monthly_cap_krw,
            "monthly_cap_krw": effective_monthly_cap_krw,
            "additional_cap_eligible": additional_cap_eligible,
            "additional_cap_rate": additional_cap_rate,
            "effective_cap_if_additional_applied_krw": effective_cap_if_additional_applied_krw,
            "additional_cap_applied": additional_cap_applied,
            "additional_cap_conditions": additional_cap_conditions,
            "planned_monthly_cost_krw": home_care_cost_krw,
            "excess_over_cap_krw": home_care_excess_krw,
            "excess_if_additional_cap_applied_krw": excess_if_additional_cap_applied_krw,
            "schedule_detail": home_care_detail,
        },
        "equipment_summary": {
            "annual_cap_krw": ANNUAL_EQUIPMENT_CAP_KRW,
            "used_amount_krw": used_equipment_amount_krw,
            "planned_amount_krw": planned_equipment_total_krw,
            "projected_total_krw": projected_equipment_total_krw,
            "excess_over_cap_krw": equipment_cap_excess_krw,
        },
        "original_final_copay_krw": original_final_copay_krw,
        "corrected_final_copay_krw": corrected_final_copay_krw,
        "violation_count": len(violations),
        "statutory_violation_count": len(critical_violations),
        "review_required_count": len(review_required_findings),
        "warning_count": len(warnings),
        "violations": violations,
        "review_required_findings": review_required_findings,
        "warnings": warnings,
        "avoided_overpayment_krw": avoided_overpayment_krw,
        "summary_message": summary_msg,
    }
