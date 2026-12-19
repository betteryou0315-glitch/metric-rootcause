# 지표 정의서

> 지표는 "이름"이 아니라 "정의"다. 같은 GMV라도 취소 포함 여부, 기준 시각에 따라 숫자가 달라진다.
> 여기 적힌 정의가 `sql/02_metrics.sql` 의 계산과 1:1로 대응한다.

| 지표 | 정의 | 분자 / 분모 | 비고 |
|---|---|---|---|
| **GMV** (북극성 지표) | 일별 결제 금액 합계 | `SUM(orders.amount)` | 취소·환불 미반영 (원천 데이터에 없음) |
| 세션 수 | 일별 `session_start` 발생 세션 수 | `COUNT(sessions)` | 기준일 = 세션 시작일 |
| CVR | 세션 → 구매 전환율 | 구매 세션 / 전체 세션 | 세션 단위 (유저 단위 아님) |
| AOV | 객단가 | GMV / 구매 세션 수 | |
| 단계별 전환율 | 이전 단계 도달 세션 중 다음 단계 도달 비율 | 예: `r_purchase` = 구매 / 결제시작 | 퍼널 병목 찾는 용도 |

## 지표 트리 (원인 분해의 뼈대)

```
GMV = 세션 수 × CVR × AOV
            CVR = r_view × r_cart × r_checkout × r_purchase
```

GMV가 움직이면 → 셋 중 무엇이 움직였나 → 그 안에서 어느 단계가 → 어느 세그먼트에서.
이 순서로 내려가면 "감"이 아니라 "구조"로 원인을 좁힐 수 있다.

## 세그먼트 차원
`platform`(ios/android/web), `app_version`, `channel`(organic/paid_search/sns/push), `user_type`(new/returning)
