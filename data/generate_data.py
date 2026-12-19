"""
가상의 커머스 앱 원천 로그를 만든다.

왜 가상 데이터인가?
  - 원인 분석 프로젝트의 핵심은 "내 분석이 진짜 원인을 찾았는가"를 증명하는 것.
  - 실제 데이터는 정답을 모르지만, 여기선 원인을 직접 심어두고(=정답지)
    분석 파이프라인이 그 원인을 맞히는지 테스트로 검증할 수 있다.

심어둔 사건 (분석하는 쪽은 모른다고 가정)
  1) 진짜 원인: 2026-11-10부터 안드로이드 앱 5.2 버전이 배포(3일에 걸쳐 확산)되고,
     5.2에서 결제 단계(checkout → purchase) 전환율이 75% → 45%로 떨어짐 (결제 버그)
  2) 미끼(red herring): 같은 주에 마케팅 예산 축소로 paid_search 유입이 20% 감소
  3) 배경 패턴: 주말 유입 증가, 매일 랜덤 노이즈

출력: data/raw/ 아래 parquet 3개 (sessions, events, orders)
"""
from pathlib import Path
import numpy as np
import pandas as pd
import duckdb

SEED = 42
START = pd.Timestamp("2026-10-01")
DAYS = 60
BASE_SESSIONS_PER_DAY = 4000
INCIDENT_DATE = pd.Timestamp("2026-11-10")   # 안드로이드 5.2 배포 시작
BUDGET_CUT_DATE = pd.Timestamp("2026-11-10")  # paid_search 예산 축소

OUT = Path(__file__).parent / "raw"

# ── 1. 세그먼트 비율 ─────────────────────────────────────────
PLATFORMS = {"ios": 0.40, "android": 0.42, "web": 0.18}
CHANNELS = {"organic": 0.40, "paid_search": 0.25, "sns": 0.20, "push": 0.15}
NEW_USER_RATE = 0.30

# ── 2. 퍼널 단계별 기본 전환율 ────────────────────────────────
#   session → view → cart → checkout → purchase
BASE_RATES = {"view": 0.72, "cart": 0.28, "checkout": 0.62, "purchase": 0.75}
BUGGY_PURCHASE_RATE = 0.45  # 안드로이드 5.2의 checkout → purchase


def android_52_share(day: pd.Timestamp) -> float:
    """안드로이드 유저 중 5.2를 쓰는 비율 (배포 후 3일에 걸쳐 90%까지)."""
    d = (day - INCIDENT_DATE).days
    if d < 0:
        return 0.0
    return min(0.9, 0.3 * (d + 1))


def make_sessions(rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    sid = 0
    for i in range(DAYS):
        day = START + pd.Timedelta(days=i)
        weekend = 1.15 if day.dayofweek >= 5 else 1.0
        n = int(BASE_SESSIONS_PER_DAY * weekend * rng.normal(1, 0.03))

        channel = rng.choice(list(CHANNELS), n, p=list(CHANNELS.values()))
        # 예산 축소: paid_search 세션의 20%를 버린다
        if day >= BUDGET_CUT_DATE:
            keep = ~((channel == "paid_search") & (rng.random(n) < 0.20))
        else:
            keep = np.ones(n, bool)
        n = keep.sum()
        channel = channel[keep]

        platform = rng.choice(list(PLATFORMS), n, p=list(PLATFORMS.values()))
        version = np.where(platform == "ios", "3.8",
                  np.where(platform == "web", "web", "5.1"))
        is_android = platform == "android"
        upgraded = is_android & (rng.random(n) < android_52_share(day))
        version = np.where(upgraded, "5.2", version)

        user_type = np.where(rng.random(n) < NEW_USER_RATE, "new", "returning")
        user_id = rng.integers(1, 60_000, n)

        rows.append(pd.DataFrame({
            "session_id": np.arange(sid, sid + n),
            "user_id": user_id,
            "session_date": day.date(),
            "platform": platform,
            "app_version": version,
            "channel": channel,
            "user_type": user_type,
        }))
        sid += n
    return pd.concat(rows, ignore_index=True)


def make_events_and_orders(s: pd.DataFrame, rng: np.random.Generator):
    n = len(s)
    # 세그먼트별 전환율 미세 차이 (현실감)
    view_p = np.full(n, BASE_RATES["view"])
    cart_p = np.full(n, BASE_RATES["cart"]) + np.where(s.user_type == "returning", 0.04, -0.06)
    checkout_p = np.full(n, BASE_RATES["checkout"]) + np.where(s.platform == "web", -0.05, 0.0)
    purchase_p = np.full(n, BASE_RATES["purchase"])
    purchase_p = np.where(s.app_version == "5.2", BUGGY_PURCHASE_RATE, purchase_p)  # ← 버그

    viewed = rng.random(n) < view_p
    carted = viewed & (rng.random(n) < cart_p)
    checked = carted & (rng.random(n) < checkout_p)
    bought = checked & (rng.random(n) < purchase_p)

    # 원천 로그는 "세션 × 이벤트" 한 줄씩 (분석가가 SQL로 퍼널을 직접 세워야 함)
    base_ts = pd.to_datetime(s.session_date) + pd.to_timedelta(rng.integers(0, 86_000, n), "s")
    events = []
    for name, mask, offset in [("session_start", np.ones(n, bool), 0),
                               ("view_item", viewed, 30),
                               ("add_to_cart", carted, 120),
                               ("begin_checkout", checked, 200),
                               ("purchase", bought, 260)]:
        events.append(pd.DataFrame({
            "session_id": s.session_id[mask].values,
            "event_name": name,
            "event_ts": (base_ts[mask] + pd.Timedelta(seconds=offset)).values,
        }))
    events = pd.concat(events, ignore_index=True)

    b = s[bought]
    orders = pd.DataFrame({
        "order_id": np.arange(len(b)),
        "session_id": b.session_id.values,
        "user_id": b.user_id.values,
        "order_date": b.session_date.values,
        # 객단가: 로그정규 분포, 평균 약 4.2만원 (사건과 무관 → AOV 가설은 기각돼야 정상)
        "amount": np.round(rng.lognormal(10.5, 0.45, len(b)), -2),
    })
    return events, orders


def main():
    rng = np.random.default_rng(SEED)
    sessions = make_sessions(rng)
    events, orders = make_events_and_orders(sessions, rng)

    OUT.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    for name, df in [("sessions", sessions), ("events", events), ("orders", orders)]:
        con.register("df", df)
        con.execute(f"COPY df TO '{OUT / name}.parquet' (FORMAT parquet)")
        con.unregister("df")
        print(f"{name:9s} {len(df):>9,} rows")


if __name__ == "__main__":
    main()
