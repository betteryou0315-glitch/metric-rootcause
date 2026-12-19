-- ============================================================
-- 02_metrics : 지표 레이어 (정의는 metrics.md 와 1:1로 맞춘다)
-- 모든 지표가 "한 곳에서 한 가지 정의"로 계산되도록 여기서만 만든다.
-- ============================================================

-- 일별 핵심 지표
CREATE OR REPLACE VIEW mart_daily AS
SELECT
    session_date,
    COUNT(*)                                        AS sessions,
    SUM(did_purchase)                               AS orders,
    SUM(revenue)                                    AS gmv,
    SUM(did_purchase) * 1.0 / COUNT(*)              AS cvr,          -- 세션 → 구매
    SUM(revenue) / NULLIF(SUM(did_purchase), 0)     AS aov,          -- 객단가
    SUM(did_view)     * 1.0 / COUNT(*)                         AS r_view,
    SUM(did_cart)     * 1.0 / NULLIF(SUM(did_view), 0)         AS r_cart,
    SUM(did_checkout) * 1.0 / NULLIF(SUM(did_cart), 0)         AS r_checkout,
    SUM(did_purchase) * 1.0 / NULLIF(SUM(did_checkout), 0)     AS r_purchase
FROM stg_session_funnel
GROUP BY session_date
ORDER BY session_date;
