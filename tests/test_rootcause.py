"""
정답지 테스트: 데이터 생성기에 심어둔 원인을 분석 파이프라인이 맞히는가?
(실무에선 정답을 모르지만, 방법론 자체가 맞는지는 이렇게 검증할 수 있다)

실행: python -m pytest tests/ -q
"""
import sys
from pathlib import Path
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "analysis"))
from rootcause import run  # noqa: E402

R = run(write_report=False)


def test_detects_incident_within_two_days():
    assert abs((R["anomaly_start"] - pd.Timestamp("2026-11-10")).days) <= 2


def test_bottleneck_is_payment_step():
    assert R["worst_stage"] == "purchase"


def test_root_cause_is_android_52():
    assert R["top_segment"] == ("app_version", "5.2")


def test_traffic_drop_traced_to_paid_search():
    assert R["top_traffic_segment"] == ("channel", "paid_search")


def test_aov_hypothesis_rejected():
    h = R["hypotheses"].set_index("가설")
    assert h.loc["H2. 객단가가 줄었다", "판정"] == "기각"
