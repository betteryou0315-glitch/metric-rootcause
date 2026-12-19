-- ============================================================
-- 03_segment_compare : 기준 기간(base) vs 비교 기간(cmp)을
-- 모든 세그먼트 차원에 대해 한 번에 비교하는 테이블
-- 파라미터: $base_start, $base_end, $cmp_start, $cmp_end
-- 결과: dimension, segment, period 별 세션·퍼널·GMV
-- ============================================================
WITH tagged AS (
    SELECT *,
        CASE WHEN session_date BETWEEN $base_start AND $base_end THEN 'base'
             WHEN session_date BETWEEN $cmp_start  AND $cmp_end  THEN 'cmp' END AS period
    FROM stg_session_funnel
),
stacked AS (   -- 차원을 세로로 쌓아서 GROUP BY 한 번으로 끝낸다
    SELECT 'platform'    AS dimension, platform    AS segment, * FROM tagged WHERE period IS NOT NULL
    UNION ALL
    SELECT 'app_version',             app_version,             * FROM tagged WHERE period IS NOT NULL
    UNION ALL
    SELECT 'channel',                 channel,                 * FROM tagged WHERE period IS NOT NULL
    UNION ALL
    SELECT 'user_type',               user_type,               * FROM tagged WHERE period IS NOT NULL
)
SELECT
    dimension,
    segment,
    period,
    COUNT(*)          AS sessions,
    SUM(did_view)     AS views,
    SUM(did_cart)     AS carts,
    SUM(did_checkout) AS checkouts,
    SUM(did_purchase) AS orders,
    SUM(revenue)      AS gmv
FROM stacked
GROUP BY ALL
ORDER BY dimension, segment, period;
