"""2026년 보건복지부·국민건강보험공단 장기요양 및 돌봄통합지원법 법정 기준 데이터 카탈로그.

모든 금액 단위는 원(KRW)이며, 외부 네트워크 호출 없이 100% 결정론적으로 참조된다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# ---------------------------------------------------------------------------
# 2026년 장기요양보험 법정 한도 및 본인부담률
# ---------------------------------------------------------------------------

ANNUAL_EQUIPMENT_CAP_KRW: int = 1_600_000

GRADE_MONTHLY_CAP_2026: dict[str, int] = {
    "1등급": 2_512_900,
    "2등급": 2_331_200,
    "3등급": 1_528_200,
    "4등급": 1_409_700,
    "5등급": 1_208_900,
    "인지지원등급": 676_320,
}

COPAY_RATES: dict[str, float] = {
    "일반": 0.15,
    "감경9": 0.09,
    "감경6": 0.06,
    "기초수급": 0.00,
    "기초의료급여": 0.00,
    "기타의료급여": 0.06,
}

# 2026년 복지용구 예비급여 시범사업 본인부담률 (일반 30%, 12개 시군구 실거주·참여사업소 확인 필수)
PILOT_BENEFIT_GENERAL_COPAY_RATE: float = 0.30
PILOT_BENEFIT_REGION_NOTICE: str = (
    "예비급여 시범사업 품목은 일반 본인부담률 30%(감경 18%/12%, 기초수급 0%)가 적용되며, "
    "서울 노원구 등 12개 시범사업 시군구 실거주 및 참여사업소 여부를 반드시 사전 확인해야 합니다."
)

# 2026년 주야간보호 월 15일 이상(1일 8시간 이상) 이용 시 월 한도 추가 산정 비율
GRADE_ADDITIONAL_CAP_RATE_2026: dict[str, float] = {
    "1등급": 0.10,
    "2등급": 0.10,
    "3등급": 0.20,
    "4등급": 0.20,
    "5등급": 0.20,
    "인지지원등급": 0.00,
}

# 2026년 등급별 허용 재가급여 서비스 (인지지원등급은 일반 방문요양 불가)
GRADE_ALLOWED_HOME_CARE_SERVICES_2026: dict[str, frozenset[str]] = {
    "1등급": frozenset({"주야간보호", "방문요양", "방문간호", "방문목욕"}),
    "2등급": frozenset({"주야간보호", "방문요양", "방문간호", "방문목욕"}),
    "3등급": frozenset({"주야간보호", "방문요양", "방문간호", "방문목욕"}),
    "4등급": frozenset({"주야간보호", "방문요양", "방문간호", "방문목욕"}),
    "5등급": frozenset({"주야간보호", "방문요양", "방문간호", "방문목욕"}),
    "인지지원등급": frozenset({"주야간보호", "방문간호", "방문목욕"}),
}

# ---------------------------------------------------------------------------
# 2026년 재가급여 법정 수가표 (1회 / 1일 기준, 원)
# ---------------------------------------------------------------------------

VISIT_CARE_FEES_2026: dict[int, int] = {
    30: 17_450,
    60: 25_320,
    90: 34_120,
    120: 43_430,
    150: 50_640,
    180: 57_020,
    210: 63_530,
    240: 70_080,
}

VISIT_BATH_FEES_2026: dict[str, int] = {
    "차량내": 88_990,
    "가정내": 80_230,
    "차량미이용": 50_100,
}

VISIT_NURSE_FEES_2026: dict[str, int] = {
    "30분미만": 42_880,
    "60분미만": 53_770,
    "60분이상": 64_690,
}

DAY_NIGHT_CARE_FEES_2026: dict[str, dict[str, int]] = {
    "1등급": {
        "3_6h": 41_820,
        "6_8h": 56_060,
        "8_10h": 69_730,
        "10_13h": 76_820,
        "13h_plus": 82_370,
    },
    "2등급": {
        "3_6h": 38_720,
        "6_8h": 51_930,
        "8_10h": 64_590,
        "10_13h": 71_160,
        "13h_plus": 76_310,
    },
    "3등급": {
        "3_6h": 35_740,
        "6_8h": 47_940,
        "8_10h": 59_640,
        "10_13h": 65_750,
        "13h_plus": 70_500,
    },
    "4등급": {
        "3_6h": 34_120,
        "6_8h": 46_300,
        "8_10h": 58_010,
        "10_13h": 64_090,
        "13h_plus": 68_860,
    },
    "5등급": {
        "3_6h": 32_490,
        "6_8h": 44_650,
        "8_10h": 56_360,
        "10_13h": 62_460,
        "13h_plus": 67_240,
    },
    "인지지원등급": {
        "3_6h": 32_490,
        "6_8h": 44_650,
        "8_10h": 56_360,
        "10_13h": 56_360,
        "13h_plus": 56_360,
    },
}

DAY_NIGHT_DURATION_HOURS: dict[str, float] = {
    "3_6h": 4.5,
    "6_8h": 7.0,
    "8_10h": 9.0,
    "10_13h": 11.0,
    "13h_plus": 13.5,
}

VISIT_NURSE_DURATION_HOURS: dict[str, float] = {
    "30분미만": 0.5,
    "60분미만": 0.75,
    "60분이상": 1.25,
}

# ---------------------------------------------------------------------------
# 2026년 공단 급여 복지용구 레지스트리 (구입 / 대여 / 겸용 + 스마트 예비급여)
# ---------------------------------------------------------------------------

EquipmentMode = Literal["purchase", "rental", "both"]


@dataclass(frozen=True)
class WelfareEquipmentItem:
    item_id: str
    name_ko: str
    mode: EquipmentMode
    purchase_price_krw: int | None
    monthly_rental_krw: int | None
    durable_years: int | None  # None이면 연간 수량 한도 적용(내구연한 없음)
    annual_qty_limit: int
    is_smart_device: bool
    risk_tags: tuple[str, ...]
    base_clinical_utility: int
    commerce_category: str
    aliases: tuple[str, ...] = ()
    is_pilot_benefit: bool = False
    registered_product_available: bool = True


EQUIPMENT_CATALOG_2026: tuple[WelfareEquipmentItem, ...] = (
    WelfareEquipmentItem(
        item_id="adult_walker",
        name_ko="성인용 보행기",
        mode="purchase",
        purchase_price_krw=240_000,
        monthly_rental_krw=None,
        durable_years=5,
        annual_qty_limit=2,
        is_smart_device=False,
        risk_tags=("낙상위험", "보행불안", "거동불편", "근력저하"),
        base_clinical_utility=84,
        commerce_category="보행·이동 보조",
        aliases=("보행기", "실버카", "롤레이터"),
    ),
    WelfareEquipmentItem(
        item_id="safety_grab_bar",
        name_ko="안전손잡이",
        mode="purchase",
        purchase_price_krw=68_000,
        monthly_rental_krw=None,
        durable_years=None,
        annual_qty_limit=10,
        is_smart_device=False,
        risk_tags=("낙상위험", "욕실위험", "화장실낙상", "보행불안", "문턱낙상"),
        base_clinical_utility=76,
        commerce_category="주거·욕실 안전",
        aliases=("안전바", "변기안전손잡이", "욕실손잡이"),
    ),
    WelfareEquipmentItem(
        item_id="non_slip_mat",
        name_ko="미끄럼방지매트",
        mode="purchase",
        purchase_price_krw=34_000,
        monthly_rental_krw=None,
        durable_years=None,
        annual_qty_limit=5,
        is_smart_device=False,
        risk_tags=("낙상위험", "욕실위험", "미끄럼위험"),
        base_clinical_utility=64,
        commerce_category="주거·욕실 안전",
        aliases=("미끄럼방지 매트", "욕실매트"),
    ),
    WelfareEquipmentItem(
        item_id="non_slip_socks",
        name_ko="미끄럼방지양말",
        mode="purchase",
        purchase_price_krw=11_500,
        monthly_rental_krw=None,
        durable_years=None,
        annual_qty_limit=6,
        is_smart_device=False,
        risk_tags=("낙상위험", "미끄럼위험", "보행불안"),
        base_clinical_utility=52,
        commerce_category="주거·욕실 안전",
        aliases=("미끄럼방지 양말", "낙상방지양말"),
    ),
    WelfareEquipmentItem(
        item_id="bath_chair",
        name_ko="목욕의자",
        mode="purchase",
        purchase_price_krw=158_000,
        monthly_rental_krw=None,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("욕실위험", "낙상위험", "목욕불편", "거동불편"),
        base_clinical_utility=80,
        commerce_category="욕실·위생 케어",
        aliases=("샤워의자", "목욕 의자"),
    ),
    WelfareEquipmentItem(
        item_id="portable_commode",
        name_ko="이동변기",
        mode="purchase",
        purchase_price_krw=220_000,
        monthly_rental_krw=None,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("야간배뇨", "화장실낙상", "거동불편", "요실금", "낙상위험"),
        base_clinical_utility=78,
        commerce_category="배설·위생 케어",
        aliases=("이동식변기",),
    ),
    WelfareEquipmentItem(
        item_id="simple_bedpan",
        name_ko="간이변기",
        mode="purchase",
        purchase_price_krw=28_000,
        monthly_rental_krw=None,
        durable_years=None,
        annual_qty_limit=2,
        is_smart_device=False,
        risk_tags=("와상", "야간배뇨", "배설불편", "요실금"),
        base_clinical_utility=62,
        commerce_category="배설·위생 케어",
        aliases=("간이 변기", "침상변기"),
    ),
    WelfareEquipmentItem(
        item_id="walking_cane",
        name_ko="지팡이",
        mode="purchase",
        purchase_price_krw=48_000,
        monthly_rental_krw=None,
        durable_years=2,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("보행불안", "낙상위험", "관절통", "근력저하"),
        base_clinical_utility=68,
        commerce_category="보행·이동 보조",
        aliases=("노인지팡이", "4발지팡이"),
    ),
    WelfareEquipmentItem(
        item_id="pressure_relief_cushion",
        name_ko="욕창예방방석",
        mode="purchase",
        purchase_price_krw=285_000,
        monthly_rental_krw=None,
        durable_years=3,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("욕창위험", "와상", "휠체어사용", "장시간좌식"),
        base_clinical_utility=82,
        commerce_category="욕창·자세 케어",
        aliases=("욕창방석", "에어방석"),
    ),
    WelfareEquipmentItem(
        item_id="posture_change_device",
        name_ko="자세변환용구",
        mode="purchase",
        purchase_price_krw=115_000,
        monthly_rental_krw=None,
        durable_years=None,
        annual_qty_limit=5,
        is_smart_device=False,
        risk_tags=("욕창위험", "와상", "체위변경"),
        base_clinical_utility=74,
        commerce_category="욕창·자세 케어",
        aliases=("체위변경쿠션", "욕창쿠션"),
    ),
    WelfareEquipmentItem(
        item_id="incontinence_pants",
        name_ko="요실금팬티",
        mode="purchase",
        purchase_price_krw=38_000,
        monthly_rental_krw=None,
        durable_years=None,
        annual_qty_limit=4,
        is_smart_device=False,
        risk_tags=("요실금", "배설불편", "야간배뇨"),
        base_clinical_utility=66,
        commerce_category="배설·위생 케어",
        aliases=("요실금 팬티", "성인용요실금팬티"),
    ),
    WelfareEquipmentItem(
        item_id="smart_diaper_sensor",
        name_ko="기저귀센서[스마트]",
        mode="purchase",
        purchase_price_krw=310_000,
        monthly_rental_krw=None,
        durable_years=3,
        annual_qty_limit=1,
        is_smart_device=True,
        risk_tags=("요실금", "와상", "욕창위험", "치매", "배설관리"),
        base_clinical_utility=86,
        commerce_category="스마트 돌봄 기기",
        aliases=("기저귀센서", "스마트기저귀센서", "배설감지센서"),
    ),
    WelfareEquipmentItem(
        item_id="oral_irrigator",
        name_ko="구강세척기",
        mode="purchase",
        purchase_price_krw=145_000,
        monthly_rental_krw=None,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("구강위생", "연하곤란", "와상", "자가관리저하"),
        base_clinical_utility=65,
        commerce_category="위생·구강 케어",
        aliases=("구강 세척기", "전동구강세척기"),
    ),
    WelfareEquipmentItem(
        item_id="wandering_detector_tag",
        name_ko="배회감지기 태그형[스마트]",
        mode="purchase",
        purchase_price_krw=165_000,
        monthly_rental_krw=None,
        durable_years=2,
        annual_qty_limit=2,
        is_smart_device=True,
        risk_tags=("배회", "치매", "인지저하", "실종위험"),
        base_clinical_utility=88,
        commerce_category="스마트 돌봄 기기",
        aliases=("배회감지기 태그형", "배회감지태그"),
    ),
    WelfareEquipmentItem(
        item_id="fall_alert_system",
        name_ko="낙상알림시스템[스마트]",
        mode="purchase",
        purchase_price_krw=390_000,
        monthly_rental_krw=None,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=True,
        risk_tags=("낙상위험", "독거", "야간이동", "응급대응", "보행불안"),
        base_clinical_utility=94,
        commerce_category="스마트 돌봄 기기",
        aliases=("낙상알림시스템", "낙상알림시스템[스마트 예비급여]", "낙상감지센서", "스마트낙상감지기"),
        registered_product_available=False,
    ),
    WelfareEquipmentItem(
        item_id="digital_pill_dispenser",
        name_ko="디지털 복약알림기[스마트 예비급여]",
        mode="purchase",
        purchase_price_krw=260_000,
        monthly_rental_krw=None,
        durable_years=3,
        annual_qty_limit=1,
        is_smart_device=True,
        risk_tags=("복약누락", "만성질환", "당뇨", "고혈압", "치매", "인지저하", "독거"),
        base_clinical_utility=92,
        commerce_category="스마트 예비급여 기기",
        aliases=("디지털 복약알림기", "복약알림기", "스마트약통"),
        is_pilot_benefit=True,
        registered_product_available=True,
    ),
    WelfareEquipmentItem(
        item_id="electric_care_bed",
        name_ko="전동침대",
        mode="rental",
        purchase_price_krw=None,
        monthly_rental_krw=72_000,
        durable_years=10,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("와상", "욕창위험", "기립곤란", "거동불편", "체위변경"),
        base_clinical_utility=90,
        commerce_category="대여 중증 케어",
        aliases=("의료용전동침대", "전동 침대"),
    ),
    WelfareEquipmentItem(
        item_id="manual_bed",
        name_ko="수동침대",
        mode="rental",
        purchase_price_krw=None,
        monthly_rental_krw=32_000,
        durable_years=10,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("와상", "기립곤란", "거동불편", "욕창위험"),
        base_clinical_utility=80,
        commerce_category="대여 중증 케어",
        aliases=("수동 침대", "의료용수동침대"),
    ),
    WelfareEquipmentItem(
        item_id="manual_wheelchair",
        name_ko="수동휠체어",
        mode="rental",
        purchase_price_krw=None,
        monthly_rental_krw=28_500,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("보행불가", "거동불편", "외출보조", "휠체어사용"),
        base_clinical_utility=85,
        commerce_category="대여 이동 보조",
        aliases=("휠체어", "수동 휠체어"),
    ),
    WelfareEquipmentItem(
        item_id="wandering_detector_gps",
        name_ko="배회감지기 GPS형[스마트]",
        mode="rental",
        purchase_price_krw=None,
        monthly_rental_krw=29_700,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=True,
        risk_tags=("배회", "치매", "인지저하", "실종위험", "독거"),
        base_clinical_utility=95,
        commerce_category="스마트 돌봄 기기",
        aliases=("배회감지기 GPS형", "GPS배회감지기", "배회감지기"),
    ),
    WelfareEquipmentItem(
        item_id="portable_bathtub",
        name_ko="이동욕조",
        mode="rental",
        purchase_price_krw=None,
        monthly_rental_krw=64_000,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("와상", "목욕불편", "거동불편"),
        base_clinical_utility=76,
        commerce_category="대여 위생 케어",
        aliases=("이동식욕조", "간이욕조"),
    ),
    WelfareEquipmentItem(
        item_id="bath_lift",
        name_ko="목욕리프트",
        mode="rental",
        purchase_price_krw=None,
        monthly_rental_krw=58_000,
        durable_years=3,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("와상", "목욕불편", "욕실위험", "거동불편"),
        base_clinical_utility=77,
        commerce_category="대여 위생 케어",
        aliases=("목욕 리프트", "욕조리프트"),
    ),
    WelfareEquipmentItem(
        item_id="pressure_relief_mattress",
        name_ko="욕창예방매트리스",
        mode="both",
        purchase_price_krw=360_000,
        monthly_rental_krw=48_000,
        durable_years=3,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("욕창위험", "와상", "체위변경"),
        base_clinical_utility=88,
        commerce_category="욕창·자세 케어",
        aliases=("욕창매트리스", "에어매트리스"),
    ),
    WelfareEquipmentItem(
        item_id="indoor_ramp",
        name_ko="실내용 경사로",
        mode="purchase",
        purchase_price_krw=180_000,
        monthly_rental_krw=None,
        durable_years=2,
        annual_qty_limit=6,
        is_smart_device=False,
        risk_tags=("문턱낙상", "낙상위험", "휠체어사용", "보행불안", "거동불편"),
        base_clinical_utility=79,
        commerce_category="주거·이동 안전",
        aliases=("문턱경사로", "실내경사로", "실내용경사로"),
    ),
    WelfareEquipmentItem(
        item_id="outdoor_ramp",
        name_ko="실외용 경사로",
        mode="both",
        purchase_price_krw=320_000,
        monthly_rental_krw=42_000,
        durable_years=8,
        annual_qty_limit=1,
        is_smart_device=False,
        risk_tags=("문턱낙상", "낙상위험", "휠체어사용", "외출보조", "거동불편"),
        base_clinical_utility=79,
        commerce_category="주거·이동 안전",
        aliases=("실외경사로", "실외용경사로", "경사로"),
    ),
    WelfareEquipmentItem(
        item_id="companion_ai_robot",
        name_ko="대화형 정서지원기기[스마트]",
        mode="both",
        purchase_price_krw=580_000,
        monthly_rental_krw=68_000,
        durable_years=5,
        annual_qty_limit=1,
        is_smart_device=True,
        risk_tags=("독거", "우울", "고립", "치매", "인지저하", "정서지원", "복약누락"),
        base_clinical_utility=91,
        commerce_category="스마트 돌봄 기기",
        aliases=("대화형 정서지원기기", "AI돌봄인형", "돌봄로봇", "정서지원기기"),
        registered_product_available=False,
    ),
)

EQUIPMENT_BY_ID: dict[str, WelfareEquipmentItem] = {
    item.item_id: item for item in EQUIPMENT_CATALOG_2026
}


def find_equipment_item(identifier: str) -> WelfareEquipmentItem | None:
    """품목 ID, 정식 한글명, 또는 별칭으로 공단 급여 복지용구를 조회한다."""
    key = identifier.strip().lower().replace(" ", "")
    if not key:
        return None
    for item in EQUIPMENT_CATALOG_2026:
        if item.item_id.lower() == key:
            return item
        if item.name_ko.lower().replace(" ", "") == key:
            return item
        for alias in item.aliases:
            if alias.lower().replace(" ", "") == key:
                return item
    # 부분 일치 보조 탐색 (예: "배회감지기" 또는 "복약알림기" 등 명확한 단일 매칭)
    partial_matches = [
        item
        for item in EQUIPMENT_CATALOG_2026
        if key in item.name_ko.lower().replace(" ", "")
        or any(key in alias.lower().replace(" ", "") for alias in item.aliases)
    ]
    if len(partial_matches) == 1:
        return partial_matches[0]
    return None


# ---------------------------------------------------------------------------
# 비급여 민간 실버 커머스 카탈로그 (공단 급여 한도와 엄격 분리)
# ---------------------------------------------------------------------------

BillingType = Literal["monthly", "one_time"]


@dataclass(frozen=True)
class SilverCommerceProduct:
    product_id: str
    name_ko: str
    coverage_status: str  # 항상 "비급여 민간 커머스"
    billing_type: BillingType
    price_krw: int
    unit_description: str
    target_conditions: tuple[str, ...]
    commerce_category: str


SILVER_COMMERCE_CATALOG_2026: tuple[SilverCommerceProduct, ...] = (
    SilverCommerceProduct(
        product_id="care_meal_diabetes_low_sodium",
        name_ko="당뇨·저염 케어식단 정기배달",
        coverage_status="비급여 민간 커머스",
        billing_type="monthly",
        price_krw=216_000,
        unit_description="월 24식 (주 6회 새벽·당일 배송)",
        target_conditions=("당뇨", "고혈압", "저염식", "식사저하", "영양저하", "독거"),
        commerce_category="실버 케어푸드 정기구독",
    ),
    SilverCommerceProduct(
        product_id="dysphagia_thickened_meal",
        name_ko="연하곤란 점도증진식",
        coverage_status="비급여 민간 커머스",
        billing_type="monthly",
        price_krw=189_000,
        unit_description="월 30포 + 맞춤형 부드러운 연화식 세트",
        target_conditions=("연하곤란", "식사저하", "구강위생", "영양저하"),
        commerce_category="실버 케어푸드 정기구독",
    ),
    SilverCommerceProduct(
        product_id="hip_protector_pants",
        name_ko="낙상보호 고관절 팬츠",
        coverage_status="비급여 민간 커머스",
        billing_type="one_time",
        price_krw=69_000,
        unit_description="충격흡수 패드 포함 1세트 (세탁 재사용)",
        target_conditions=("낙상위험", "골다공증", "보행불안", "야간배뇨"),
        commerce_category="실버 안전·보호 용품",
    ),
    SilverCommerceProduct(
        product_id="senior_high_protein_drink",
        name_ko="시니어 고단백 영양음료",
        coverage_status="비급여 민간 커머스",
        billing_type="monthly",
        price_krw=78_000,
        unit_description="월 30팩 (1일 1팩, 저당·고단백)",
        target_conditions=("영양저하", "식사저하", "근력저하", "체중감소", "당뇨"),
        commerce_category="실버 영양 보충 구독",
    ),
    SilverCommerceProduct(
        product_id="home_bp_glucose_kit",
        name_ko="가정용 혈압·혈당 연동키트",
        coverage_status="비급여 민간 커머스",
        billing_type="one_time",
        price_krw=128_000,
        unit_description="블루투스 혈압계 + 혈당측정기·시험지 스타터킷",
        target_conditions=("고혈압", "당뇨", "만성질환", "복약누락"),
        commerce_category="실버 홈헬스케어 기기",
    ),
)

# ---------------------------------------------------------------------------
# 2026.3.27 시행 돌봄통합지원법 4대 분야 지자체 연계 서비스 레지스트리
# ---------------------------------------------------------------------------

IntegratedCarePillar = Literal["보건의료", "건강관리", "장기요양", "일상생활돌봄"]


@dataclass(frozen=True)
class IntegratedCareLocalService:
    service_id: str
    pillar: IntegratedCarePillar
    name_ko: str
    provider_type: str
    trigger_tags: tuple[str, ...]
    estimated_monthly_voucher_krw: int
    summary_ko: str


INTEGRATED_CARE_LOCAL_SERVICES_2026: tuple[IntegratedCareLocalService, ...] = (
    IntegratedCareLocalService(
        service_id="home_medical_center",
        pillar="보건의료",
        name_ko="장기요양 재택의료센터 방문진료",
        provider_type="지자체 지정 의원·보건소 다학제팀(의사·간호사·사회복지사)",
        trigger_tags=("만성질환", "당뇨", "고혈압", "와상", "거동불편", "퇴원직후", "고혈압악화", "긴급개입"),
        estimated_monthly_voucher_krw=0,
        summary_ko="거동 불편 어르신 가정에 의사·간호사가 월 1~2회 직접 방문 진료 및 간호계획 수립",
    ),
    IntegratedCareLocalService(
        service_id="visiting_pharmacy_consult",
        pillar="보건의료",
        name_ko="다제약물 방문 복약상담",
        provider_type="지역 약사회·공단 다제약물 관리사업",
        trigger_tags=("복약누락", "만성질환", "당뇨", "고혈압", "치매", "인지저하"),
        estimated_monthly_voucher_krw=0,
        summary_ko="만성질환 다제약물 복용 어르신 대상 약사 가정방문 정리 및 중복투약 점검",
    ),
    IntegratedCareLocalService(
        service_id="discharge_transition_link",
        pillar="보건의료",
        name_ko="퇴원환자 지역사회 통합돌봄 연계",
        provider_type="권역책임의료기관·시군구 통합돌봄 전담창구",
        trigger_tags=("퇴원직후", "낙상위험", "와상", "긴급개입"),
        estimated_monthly_voucher_krw=150_000,
        summary_ko="급성기·요양병원 퇴원 직후 30일 골든타임 집중 재가·의료·주거 통합 연계",
    ),
    IntegratedCareLocalService(
        service_id="dementia_cognitive_rehab",
        pillar="건강관리",
        name_ko="치매안심센터 방문·쉼터 인지재활",
        provider_type="시군구 치매안심센터",
        trigger_tags=("치매", "인지저하", "배회", "우울", "고립"),
        estimated_monthly_voucher_krw=0,
        summary_ko="경증 치매·인지저하 어르신 맞춤형 인지훈련 및 배회 인식표·지문 사전등록",
    ),
    IntegratedCareLocalService(
        service_id="visiting_oral_nutrition",
        pillar="건강관리",
        name_ko="방문 구강·영양 집중관리",
        provider_type="보건소 건강증진팀·지역 영양사",
        trigger_tags=("연하곤란", "영양저하", "식사저하", "구강위생", "당뇨"),
        estimated_monthly_voucher_krw=0,
        summary_ko="섭취량 급감·연하곤란 어르신 대상 구강 위생 지도 및 맞춤형 영양 처방",
    ),
    IntegratedCareLocalService(
        service_id="integrated_home_care_one_stop",
        pillar="장기요양",
        name_ko="통합재가급여 (방문요양·목욕·간호 원스톱)",
        provider_type="지정 통합재가기관",
        trigger_tags=("와상", "거동불편", "목욕불편", "만성질환", "장기요양"),
        estimated_monthly_voucher_krw=0,
        summary_ko="단일 통합재가기관에서 방문요양·방문목욕·방문간호를 통합 스케줄링",
    ),
    IntegratedCareLocalService(
        service_id="local_meal_delivery_voucher",
        pillar="일상생활돌봄",
        name_ko="지자체 맞춤형 식사·영양배달 바우처",
        provider_type="읍면동 통합돌봄 창구·사회복지관",
        trigger_tags=("독거", "식사저하", "영양저하", "당뇨", "고혈압", "저염식"),
        estimated_monthly_voucher_krw=120_000,
        summary_ko="독거·영양취약 어르신 대상 지자체 식사배달 바우처 지원 (민간 케어식단 연계 가능)",
    ),
    IntegratedCareLocalService(
        service_id="hospital_escort_service",
        pillar="일상생활돌봄",
        name_ko="병원동행 안심매니저 서비스",
        provider_type="시군구 통합돌봄 수행기관",
        trigger_tags=("독거", "보행불안", "거동불편", "치매", "만성질환"),
        estimated_monthly_voucher_krw=80_000,
        summary_ko="외래 진료·약국 수령 전 과정 동행 매니저 지원으로 미방문·복약중단 예방",
    ),
    IntegratedCareLocalService(
        service_id="home_safety_renovation",
        pillar="일상생활돌봄",
        name_ko="낙상예방 주거환경개선 (문턱제거·미끄럼방지 시공)",
        provider_type="지자체 주거돌봄 사업단",
        trigger_tags=("낙상위험", "문턱낙상", "욕실위험", "보행불안", "화장실낙상"),
        estimated_monthly_voucher_krw=100_000,
        summary_ko="화장실·현관 문턱 제거, 벽면 안전바 시공 등 복지용구 보완 주거개선 지원",
    ),
    IntegratedCareLocalService(
        service_id="emergency_safety_iot",
        pillar="일상생활돌봄",
        name_ko="응급안전안심서비스 (화재·활동감지 IoT)",
        provider_type="지자체 노인맞춤돌봄 수행기관·119 연계",
        trigger_tags=("독거", "낙상위험", "야간이동", "응급대응", "배회"),
        estimated_monthly_voucher_krw=0,
        summary_ko="독거 어르신 가정 활동·응급호출기 설치 및 119 자동 신고 연계",
    ),
)

# ---------------------------------------------------------------------------
# 입력 정규화 헬퍼 (경계 검증)
# ---------------------------------------------------------------------------

_GRADE_ALIASES: dict[str, str] = {
    "1": "1등급",
    "1등급": "1등급",
    "2": "2등급",
    "2등급": "2등급",
    "3": "3등급",
    "3등급": "3등급",
    "4": "4등급",
    "4등급": "4등급",
    "5": "5등급",
    "5등급": "5등급",
    "인지지원": "인지지원등급",
    "인지지원등급": "인지지원등급",
    "인지": "인지지원등급",
}

_AMBIGUOUS_COPAY_ALIASES: frozenset[str] = frozenset(
    {"수급자", "의료급여", "의료급여수급자"}
)

_COPAY_ALIASES: dict[str, str] = {
    "일반": "일반",
    "일반15": "일반",
    "일반(15%)": "일반",
    "15%": "일반",
    "감경9": "감경9",
    "감경9%": "감경9",
    "감경(9%)": "감경9",
    "9%": "감경9",
    "40%감경": "감경9",
    "감경6": "감경6",
    "감경6%": "감경6",
    "감경(6%)": "감경6",
    "6%": "감경6",
    "60%감경": "감경6",
    "기초수급": "기초수급",
    "기초생활수급": "기초수급",
    "기초생활수급자": "기초수급",
    "0%": "기초수급",
    "기초의료급여": "기초의료급여",
    "의료급여면제": "기초의료급여",
    "기타의료급여": "기타의료급여",
    "의료급여감경": "기타의료급여",
    "의료급여6%": "기타의료급여",
}


def normalize_grade(grade: str) -> str:
    """장기요양 등급 문자열을 2026년 법정 표준 키로 정규화한다."""
    cleaned = grade.strip().replace(" ", "")
    normalized = _GRADE_ALIASES.get(cleaned)
    if normalized is None:
        valid = ", ".join(GRADE_MONTHLY_CAP_2026.keys())
        raise ValueError(f"지원하지 않는 장기요양 등급입니다: '{grade}'. 허용값: {valid}")
    return normalized


def normalize_copay_tier(copay_tier: str) -> str:
    """본인부담률 구분 문자열을 표준 키로 정규화한다."""
    cleaned = copay_tier.strip().replace(" ", "")
    if cleaned in _AMBIGUOUS_COPAY_ALIASES:
        raise ValueError(
            f"모호한 본인부담 구분입니다: '{copay_tier}'. "
            "면제 대상은 '기초수급'(0%) 또는 '기초의료급여'(0%), "
            "감경 대상은 '기타의료급여'(6%)로 명확히 지정해 주세요."
        )
    normalized = _COPAY_ALIASES.get(cleaned)
    if normalized is None:
        valid = ", ".join(COPAY_RATES.keys())
        raise ValueError(f"지원하지 않는 본인부담 구분입니다: '{copay_tier}'. 허용값: {valid}")
    return normalized
