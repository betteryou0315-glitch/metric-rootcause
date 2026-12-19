-- ============================================================
-- 01_staging : 원천 로그를 세션 단위 퍼널 테이블로 정리
-- 원천 events 는 "세션 × 이벤트" 한 줄씩이라 바로 지표를 못 뽑는다.
-- 세션당 한 줄, 단계별 도달 여부(0/1) 컬럼으로 펼친다.
-- ============================================================
CREATE OR REPLACE VIEW stg_session_funnel AS
WITH reached AS (
    SELECT
        session_id,
        MAX(CASE WHEN event_name = 'view_item'      THEN 1 ELSE 0 END) AS did_view,
        MAX(CASE WHEN event_name = 'add_to_cart'    THEN 1 ELSE 0 END) AS did_cart,
        MAX(CASE WHEN event_name = 'begin_checkout' THEN 1 ELSE 0 END) AS did_checkout,
        MAX(CASE WHEN event_name = 'purchase'       THEN 1 ELSE 0 END) AS did_purchase
    FROM events
    GROUP BY session_id
),
revenue AS (
    SELECT session_id, SUM(amount) AS revenue
    FROM orders
    GROUP BY session_id
)
SELECT
    s.session_id,
    s.session_date,
    s.platform,
    s.app_version,
    s.channel,
    s.user_type,
    r.did_view,
    r.did_cart,
    r.did_checkout,
    r.did_purchase,
    COALESCE(v.revenue, 0) AS revenue
FROM sessions s
JOIN reached r USING (session_id)
LEFT JOIN revenue v USING (session_id);
