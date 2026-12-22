# -*- coding: utf-8 -*-
"""P2-4 数值主张复算闸测试——验收口径：构造错误倍数的红测被拦截。"""
from app.services.numeric_recheck import (
    apply_gate, extract_multiplier_claims, recheck_observation)


def test_extract_multiplier_claims():
    claims = extract_multiplier_claims("违约金高达日租金的 2.4 倍，另有 3 倍条款。")
    assert [c["value"] for c in claims] == [2.4, 3.0]


def test_correct_multiplier_passes():
    """合同写明 3 倍 → 观察主张 3 倍 = 有出处，不打回。"""
    obs = "违约金为日租金的 3 倍，过高。"
    contract = "乙方每日应按日租金的 3 倍支付违约金。"
    assert recheck_observation(obs, contract) == []


def test_wrong_multiplier_intercepted():
    """红测（PRD 验收）：构造错误倍数的观察被拦截——合同 3 倍，观察称 2.4 倍。"""
    obs = "违约金高达日租金的 2.4 倍。"
    contract = "乙方每日应按日租金的 3 倍支付违约金。"
    bad = recheck_observation(obs, contract)
    assert bad and bad[0]["claimed"] == 2.4


def test_no_multiplier_observation_untouched():
    assert recheck_observation("付款期限过短，仅七日。", "付款期限为七日。") == []


def test_apply_gate_flags_and_ledgers():
    obs = [{"segment": "D", "comment": "违约金高达日租金的 2.4 倍，建议复核。"}]
    contract = "乙方每日应按日租金的 3 倍支付违约金。"
    out, ledger = apply_gate(obs, contract)
    assert out[0]["numeric_mismatch"] is True
    assert "【数值复算不符】" in out[0]["comment"]
    assert "2.4 倍" in out[0]["comment"] and "无出处" in out[0]["comment"]
    assert ledger and ledger[0]["claims"] == ["2.4 倍"]
    assert ledger[0]["segment"] == "D"


def test_apply_gate_clean_observation_untouched():
    obs = [{"segment": "B", "comment": "交付期限约定明确。"}]
    out, ledger = apply_gate(obs, "交付期限为三十日。")
    assert out[0] == obs[0] and ledger == []


def test_apply_gate_tolerates_non_dict_rows():
    """非 dict 行原样放行不炸；倍数主张在合同无出处时正确打回。"""
    out, ledger = apply_gate(["garbage", {"comment": "正常观察 1.5 倍口径"}], "")
    assert out[0] == "garbage"
    assert out[1]["numeric_mismatch"] is True  # 空合同无出处=打回正确
    assert ledger
