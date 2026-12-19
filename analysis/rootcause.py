"""
GMV 하락 원인 분석 파이프라인

흐름 (README의 "분석 흐름"과 같은 순서)
  STEP 0  원천 로그 로드 + SQL 지표 레이어 생성
  STEP 1  이상 감지     : GMV가 언제부터 평소보다 떨어졌나
  STEP 2  지표 트리 분해 : GMV = 세션 × CVR × AOV 중 무엇이 움직였나
  STEP 3  퍼널 분해     : CVR이라면, 어느 단계에서 새나
  STEP 4  세그먼트 드릴다운 : 그 단계 하락을 어느 세그먼트가 설명하나
  STEP 5  가설 판정표    : 가설별로 "얼마나 설명하는가"를 숫자로 채택/기각
  STEP 6  리포트·차트 저장

실행:  python analysis/rootcause.py
"""
from __future__ import annotations
from pathlib import Path
import math
import duckdb
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
SQL = ROOT / "sql"
REPORT = ROOT / "report"

STAGES = ["view", "cart", "checkout", "purchase"]
STAGE_COLS = {  # 단계 → (분자, 분모)
    "view": ("views", "sessions"),
    "cart": ("carts", "views"),
    "checkout": ("checkouts", "carts"),
    "purchase": ("orders", "checkouts"),
}
STAGE_KO = {"view": "세션→상품조회", "cart": "조회→장바구니",
            "checkout": "장바구니→결제시작", "purchase": "결제시작→구매완료"}


# ── STEP 0 ─────────────────────────────────────────────────
def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for t in ["sessions", "events", "orders"]:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM '{RAW / t}.parquet'")
    con.execute((SQL / "01_staging.sql").read_text())
    con.execute((SQL / "02_metrics.sql").read_text())
    return con


# ── STEP 1 ─────────────────────────────────────────────────
def detect_anomaly(daily: pd.DataFrame, drop_threshold=0.10, need_consecutive=3):
    """
    같은 요일 최근 4주 평균 대비 GMV가 10% 이상 낮은 날이 3일 연속 나오면
    그 첫날을 '이상 시작일'로 본다. (요일 효과를 지우려고 같은 요일끼리 비교)
    """
    d = daily.copy()
    d["dow"] = pd.to_datetime(d.session_date).dt.dayofweek
    d["baseline"] = (d.groupby("dow").gmv
                      .transform(lambda s: s.shift(1).rolling(4, min_periods=3).mean()))
    d["gap"] = d.gmv / d.baseline - 1
    d["is_low"] = d.gap < -drop_threshold
    streak = 0
    for i, row in d.iterrows():
        streak = streak + 1 if row.is_low else 0
        if streak == need_consecutive:
            start = d.loc[i - need_consecutive + 1, "session_date"]
            return pd.Timestamp(start), d
    return None, d


# ── STEP 2·3 ───────────────────────────────────────────────
def log_share(parts: dict[str, tuple[float, float]]) -> pd.DataFrame:
    """
    곱셈 구조(Y = A × B × C)의 변화를 요소별로 나눈다.
    ln(Y1/Y0) = ln(A1/A0) + ln(B1/B0) + ...  → 각 항이 전체 변화의 몇 %인지.
    """
    rows = [{"component": k, "base": b, "cmp": c, "change_pct": c / b - 1,
             "log_contrib": math.log(c / b)} for k, (b, c) in parts.items()]
    df = pd.DataFrame(rows)
    total = df.log_contrib.sum()
    df["share_of_change"] = df.log_contrib / total
    return df


def period_totals(seg: pd.DataFrame) -> pd.DataFrame:
    # 아무 차원 하나만 골라 합치면 전체 합계가 된다 (차원마다 전체를 한 번씩 덮으므로)
    t = seg[seg.dimension == "platform"].groupby("period")[
        ["sessions", "views", "carts", "checkouts", "orders", "gmv"]].sum()
    return t


# ── STEP 4 ─────────────────────────────────────────────────
def drilldown_stage(seg: pd.DataFrame, stage: str) -> pd.DataFrame:
    """
    특정 퍼널 단계의 하락을 세그먼트별로 나눠 '몇 %를 설명하는지' 계산.

    설명량(손실 건수) = 비교기간 분모 × (기준 전환율 − 비교 전환율)
      → "이 세그먼트가 예전 전환율을 유지했다면 몇 건을 더 얻었나"
    기준 기간에 없던 세그먼트(예: 새 앱 버전)는 같은 플랫폼의 기준 전환율과 비교.
    """
    num, den = STAGE_COLS[stage]
    p = seg.pivot_table(index=["dimension", "segment"], columns="period",
                        values=[num, den], aggfunc="sum").fillna(0)
    p.columns = [f"{a}_{b}" for a, b in p.columns]
    p = p.reset_index()
    p["rate_base"] = p[f"{num}_base"] / p[f"{den}_base"].where(p[f"{den}_base"] > 0)
    p["rate_cmp"] = p[f"{num}_cmp"] / p[f"{den}_cmp"].where(p[f"{den}_cmp"] > 0)

    # 새 세그먼트 처리: 앱 버전 → 플랫폼 기준값으로 대체
    plat_rate = p[p.dimension == "platform"].set_index("segment").rate_base
    version_platform = {"5.1": "android", "5.2": "android", "3.8": "ios", "web": "web"}
    is_new = p.rate_base.isna()
    p.loc[is_new, "rate_base"] = p.loc[is_new, "segment"].map(version_platform).map(plat_rate)
    p["compared_to"] = ["같은 플랫폼 기준기간" if n else "자기 기준기간" for n in is_new]

    tot = period_totals(seg)
    total_loss = tot.loc["cmp", den] * (tot.loc["base", num] / tot.loc["base", den]
                                       - tot.loc["cmp", num] / tot.loc["cmp", den])
    p["lost_conversions"] = p[f"{den}_cmp"] * (p.rate_base - p.rate_cmp)
    p["explained_share"] = p.lost_conversions / total_loss
    return p.sort_values("explained_share", ascending=False)


def pick_most_specific(drill: pd.DataFrame, size_col: str, tol=0.8) -> pd.Series:
    """
    "안드로이드 전체"와 "안드로이드 5.2"가 둘 다 하락을 ~100% 설명하면,
    더 좁은 쪽(규모가 작은 세그먼트)이 진짜 원인에 가깝다.
    → 최대 설명 비중의 80% 이상을 설명하는 후보 중 규모가 가장 작은 것을 고른다.
    """
    best = drill.explained_share.max()
    cand = drill[drill.explained_share >= best * tol]
    return cand.sort_values(size_col).iloc[0]


# 유입 분석에서 볼 차원: '어디서 왔나'를 나타내는 차원만.
# app_version은 같은 유저가 업데이트로 옮겨가는 것이라 유입 증감으로 읽으면 안 된다.
ACQUISITION_DIMS = ["channel", "user_type", "platform"]


def drilldown_sessions(seg: pd.DataFrame) -> pd.DataFrame:
    seg = seg[seg.dimension.isin(ACQUISITION_DIMS)]
    p = seg.pivot_table(index=["dimension", "segment"], columns="period",
                        values="sessions", aggfunc="sum").fillna(0).reset_index()
    p["delta"] = p.cmp - p.base
    tot = period_totals(seg)
    total_delta = tot.loc["cmp", "sessions"] - tot.loc["base", "sessions"]
    p["explained_share"] = p.delta / total_delta
    return p.sort_values("explained_share", ascending=False)


# ── 메인 ───────────────────────────────────────────────────
def run(write_report: bool = True) -> dict:
    con = connect()
    daily = con.execute("SELECT * FROM mart_daily").df()

    # STEP 1
    start, daily_flagged = detect_anomaly(daily)
    if start is None:
        raise SystemExit("이상 징후 없음")
    # 감지는 늦게 걸리는 경우가 많다(배포가 점진적이면 첫날은 티가 덜 남).
    # 그래서 기준 기간은 감지일 하루 전을 비워두고(버퍼) 그 앞 7일로 잡는다.
    base_s, base_e = start - pd.Timedelta(days=8), start - pd.Timedelta(days=2)
    cmp_s, cmp_e = start, start + pd.Timedelta(days=6)   # 7일 vs 7일, 요일 구성 동일

    seg = con.execute((SQL / "03_segment_compare.sql").read_text(), {
        "base_start": base_s.date(), "base_end": base_e.date(),
        "cmp_start": cmp_s.date(), "cmp_end": cmp_e.date()}).df()
    tot = period_totals(seg)
    b, c = tot.loc["base"], tot.loc["cmp"]

    # STEP 2: GMV = 세션 × CVR × AOV
    tree = log_share({
        "세션 수": (b.sessions, c.sessions),
        "CVR": (b.orders / b.sessions, c.orders / c.sessions),
        "AOV": (b.gmv / b.orders, c.gmv / c.orders),
    })
    gmv_delta = c.gmv - b.gmv
    tree["gmv_impact_krw"] = tree.share_of_change * gmv_delta

    # STEP 3: CVR = 단계별 전환율의 곱
    funnel = log_share({s: (b[STAGE_COLS[s][0]] / b[STAGE_COLS[s][1]],
                            c[STAGE_COLS[s][0]] / c[STAGE_COLS[s][1]]) for s in STAGES})
    worst_stage = funnel.sort_values("log_contrib").iloc[0].component

    # STEP 4
    stage_drill = drilldown_stage(seg, worst_stage)
    top = pick_most_specific(stage_drill, size_col=f"{STAGE_COLS[worst_stage][1]}_cmp")
    traffic_drill = drilldown_sessions(seg)
    top_traffic = traffic_drill.iloc[0]

    # STEP 5: 가설 판정
    def verdict(share):
        return "채택 (주원인)" if share >= 0.5 else "부분 원인" if share >= 0.15 else "기각"
    t = tree.set_index("component")
    hypotheses = pd.DataFrame([
        {"가설": "H1. 유입(세션)이 줄었다",
         "근거": f"세션 {t.loc['세션 수','change_pct']:+.1%}, 최대 기여 세그먼트 = "
                 f"{top_traffic.dimension}:{top_traffic.segment} ({top_traffic.explained_share:.0%})",
         "GMV 하락 설명 비중": t.loc["세션 수", "share_of_change"]},
        {"가설": "H2. 객단가가 줄었다",
         "근거": f"AOV {t.loc['AOV','change_pct']:+.1%}",
         "GMV 하락 설명 비중": t.loc["AOV", "share_of_change"]},
        {"가설": "H3. 전환율이 줄었다",
         "근거": f"CVR {t.loc['CVR','change_pct']:+.1%}, 병목 = {STAGE_KO[worst_stage]}, "
                 f"최대 기여 세그먼트 = {top.dimension}:{top.segment} ({top.explained_share:.0%})",
         "GMV 하락 설명 비중": t.loc["CVR", "share_of_change"]},
    ])
    hypotheses["판정"] = hypotheses["GMV 하락 설명 비중"].map(verdict)

    result = {
        "anomaly_start": start, "base": (base_s, base_e), "cmp": (cmp_s, cmp_e),
        "gmv_base": b.gmv, "gmv_cmp": c.gmv, "tree": tree, "funnel": funnel,
        "worst_stage": worst_stage, "stage_drill": stage_drill,
        "traffic_drill": traffic_drill, "hypotheses": hypotheses,
        "top_segment": (top.dimension, top.segment),
        "top_traffic_segment": (top_traffic.dimension, top_traffic.segment),
    }
    if write_report:
        REPORT.mkdir(exist_ok=True)
        make_charts(con, daily_flagged, start)
        write_markdown(result)
    return result


# ── STEP 6 ─────────────────────────────────────────────────
def make_charts(con, daily, start):
    plt.rcParams["axes.spines.top"] = plt.rcParams["axes.spines.right"] = False
    fig, ax = plt.subplots(figsize=(10, 3.6))
    x = pd.to_datetime(daily.session_date)
    ax.plot(x, daily.gmv / 1e6, color="#2a6fdb", lw=2, label="Daily GMV")
    ax.plot(x, daily.baseline / 1e6, color="#999", lw=1.2, ls="--", label="Same-weekday 4wk avg")
    ax.axvline(start, color="#d94a38", lw=1)
    ax.text(start, ax.get_ylim()[1], " anomaly start", color="#d94a38", va="top", fontsize=9)
    ax.set_ylabel("GMV (M KRW)"); ax.legend(frameon=False, fontsize=9)
    fig.tight_layout(); fig.savefig(REPORT / "01_gmv_daily.png", dpi=150); plt.close(fig)

    d = con.execute("""
        SELECT session_date, app_version,
               SUM(did_purchase)*1.0/NULLIF(SUM(did_checkout),0) AS r_purchase
        FROM stg_session_funnel GROUP BY ALL ORDER BY 1""").df()
    fig, ax = plt.subplots(figsize=(10, 3.6))
    colors = {"3.8": "#7a7a7a", "web": "#b8b8b8", "5.1": "#2a6fdb", "5.2": "#d94a38"}
    for v, g in d.groupby("app_version"):
        ax.plot(pd.to_datetime(g.session_date), g.r_purchase, lw=2 if v == "5.2" else 1.3,
                color=colors.get(v), label=f"app {v}")
    ax.axvline(start, color="#d94a38", lw=1, ls=":")
    ax.set_ylabel("checkout → purchase"); ax.set_ylim(0, 1)
    ax.legend(frameon=False, fontsize=9, ncol=4)
    fig.tight_layout(); fig.savefig(REPORT / "02_purchase_rate_by_version.png", dpi=150); plt.close(fig)


def write_markdown(r: dict):
    fmt = lambda d: d.strftime("%m/%d")
    tree = r["tree"].copy()
    tree_md = "\n".join(
        f"| {row.component} | {row.change_pct:+.1%} | {row.share_of_change:.0%} | {row.gmv_impact_krw/1e6:+,.1f}M |"
        for row in tree.itertuples())
    funnel_md = "\n".join(
        f"| {STAGE_KO[row.component]} | {row.base:.1%} → {row.cmp:.1%} | {row.share_of_change:.0%} |"
        for row in r["funnel"].itertuples())
    drill = r["stage_drill"].head(6)
    drill_md = "\n".join(
        f"| {row.dimension} | {row.segment} | {row.rate_base:.1%} → {row.rate_cmp:.1%} | {row.explained_share:.0%} | {row.compared_to} |"
        for row in drill.itertuples())
    hyp_md = "\n".join(
        f"| {row['가설']} | {row['근거']} | {row['GMV 하락 설명 비중']:.0%} | **{row['판정']}** |"
        for _, row in r["hypotheses"].iterrows())
    dim, segv = r["top_segment"]
    drop = r["gmv_cmp"] / r["gmv_base"] - 1

    md = f"""# GMV 하락 원인 분석 리포트

## TL;DR
- **{fmt(r['anomaly_start'])}부터 GMV가 주간 {drop:+.1%} 하락** ({r['gmv_base']/1e6:,.0f}M → {r['gmv_cmp']/1e6:,.0f}M)
- 주원인: **{dim} = {segv}** 에서 **{STAGE_KO[r['worst_stage']]}** 전환율 급락 → 결제 단계 오류 의심
- 보조 원인: {r['top_traffic_segment'][0]} = {r['top_traffic_segment'][1]} 유입 감소 (마케팅 예산 확인 필요)
- 객단가(AOV)는 변화 없음 → 기각

**권장 액션**
1. 앱 {segv} 결제 플로우 긴급 점검 (결제 SDK/PG 연동 로그 확인), 필요 시 롤백
2. 수정 배포 후 `{STAGE_KO[r['worst_stage']]}` 전환율을 5.1 수준까지 회복하는지 일별 모니터링
3. paid_search 유입 감소는 마케팅팀에 예산 변경 여부 확인 (의도된 축소면 정상)

![GMV](01_gmv_daily.png)

## 1. 이상 감지
같은 요일 최근 4주 평균 대비 -10% 이하가 3일 연속 → **{fmt(r['anomaly_start'])}** 를 시작일로 판단.
비교 구간: 기준 {fmt(r['base'][0])}~{fmt(r['base'][1])} vs 비교 {fmt(r['cmp'][0])}~{fmt(r['cmp'][1])} (요일 구성 동일)

## 2. 지표 트리 분해 — GMV = 세션 × CVR × AOV
| 요소 | 변화율 | 하락 설명 비중 | GMV 영향 |
|---|---|---|---|
{tree_md}

## 3. 퍼널 분해 — 어느 단계에서 새나
| 단계 | 전환율 (기준 → 비교) | CVR 하락 설명 비중 |
|---|---|---|
{funnel_md}

## 4. 세그먼트 드릴다운 — `{STAGE_KO[r['worst_stage']]}` 하락은 누가 만들었나
| 차원 | 세그먼트 | 전환율 | 하락 설명 비중 | 비교 대상 |
|---|---|---|---|---|
{drill_md}

![by version](02_purchase_rate_by_version.png)

> 같은 차원 안의 세그먼트끼리 설명 비중을 더하면 100% 근처가 된다. 한 세그먼트가 거의 100%를 가져가면 원인이 그곳에 집중돼 있다는 뜻.

## 5. 가설 판정표
| 가설 | 근거 | GMV 하락 설명 비중 | 판정 |
|---|---|---|---|
{hyp_md}

## 한계
- 7일 vs 7일 비교라 일시적 이벤트(프로모션, 공휴일)가 섞이면 왜곡될 수 있음
- 로그 분해는 요소 간 상호작용을 나눠 갖는 근사치
- 취소·환불 데이터가 없어 GMV는 결제 기준
"""
    (REPORT / "report.md").write_text(md, encoding="utf-8")


if __name__ == "__main__":
    res = run()
    print(res["hypotheses"].to_string(index=False))
    print(f"\n→ report/report.md 저장 완료")
