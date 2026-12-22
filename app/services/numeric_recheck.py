# -*- coding: utf-8 -*-
"""P2-4 数值主张自动复算闸（盲测整改 PRD；病灶=违约金倍数/年化/基数放大
是高频硬伤——MA 侧 77 分卷「2.4 倍日租金」同类风险）。

观察层产出的数值主张走代码复算：
- 提取观察文本中的倍数主张（「X 倍」「X.x 倍」）
- 对照合同原文：主张的倍数必须在合同中有**同一数值**的倍数表述或对应
  基数计算可复核（如「日租金 200 元、违约金 400 元/日」隐含 2 倍）
- 主张倍数在合同中无出处 → 数值不符 → 该观察打回（打 numeric_mismatch
  标记+审计账；观察为建议性质，档位不受影响——铁律 3 同构）

保守口径：只拦「观察主张的倍数在合同中完全无出处」的硬伤（红测验收）；
合同以不同表述承载同一倍数（如元值换算）不误伤——合同原文含同一数字+
「倍」即算有出处，元值换算路径留 LLM 复核不进本闸。

纯函数零 LLM；失败=放行原样（观察为建议性质，复算闸自身出错不得吞观察）。
"""
from __future__ import annotations

import re
from typing import Any

# 观察文本中的倍数主张（含小数；「2.4 倍」「2倍」）
_MULTIPLIER_CLAIM = re.compile(r"(\d{1,3}(?:\.\d{1,2})?)\s*倍")

# 元值线索（合同以金额承载倍数关系时的辅助出处判定）——命中即放行
_MONEY_CONTEXT = re.compile(r"(日租金|月租金|租金|工资|报酬|费用|金额|元)")


def extract_multiplier_claims(text: str) -> list[dict[str, Any]]:
    """提取观察文本中的倍数主张 [{value, span}]。"""
    out: list[dict[str, Any]] = []
    for m in _MULTIPLIER_CLAIM.finditer(text or ""):
        try:
            value = float(m.group(1))
        except ValueError:
            continue
        out.append({"value": value, "span": (m.start(), m.end()),
                    "raw": m.group(0)})
    return out


def recheck_observation(obs_text: str, contract_text: str) -> list[dict[str, Any]]:
    """复算一条观察的倍数主张。返回不符清单（空=全部有出处或无主张）。

    出处判定：主张倍数 N 在合同原文存在「N 倍」表述 → 有出处；
    否则若合同同段含金额语境且主张数字在合同出现 → 疑似元值换算 → 放行
    （保守：只拦完全无出处的硬伤，红测口径）。
    """
    mismatches: list[dict[str, Any]] = []
    contract = contract_text or ""
    for claim in extract_multiplier_claims(obs_text):
        n = claim["value"]
        # 合同存在同一数值的倍数表述 → 有出处
        pat = re.compile(rf"{re.escape(claim['raw'].split('倍')[0].strip())}\s*倍")
        if pat.search(contract):
            continue
        # 元值换算保守放行：主张数字在合同出现且处于金额语境
        num_str = claim["raw"].split("倍")[0].strip()
        if num_str in contract and _MONEY_CONTEXT.search(contract):
            continue
        mismatches.append({"claimed": n, "raw": claim["raw"],
                           "span": claim["span"]})
    return mismatches


def apply_gate(
    observations: list[dict[str, Any]],
    contract_text: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """批量复算观察列表。返回 (observations', ledger)。

    不符观察打 numeric_mismatch 标记并在 comment 前缀警示；**不删除**
    （观察为建议性质，打回=显式标记交人工裁决，与铁律 3 同构）。
    """
    ledger: list[dict[str, Any]] = []
    out: list[dict[str, Any]] = []
    for obs in observations:
        if not isinstance(obs, dict):
            out.append(obs)
            continue
        text_blob = " ".join(str(obs.get(k) or "") for k in
                             ("comment", "text", "summary", "note"))
        bad = recheck_observation(text_blob, contract_text)
        if bad:
            obs = dict(obs)
            obs["numeric_mismatch"] = True
            obs["comment"] = ("【数值复算不符】" + "、".join(
                f"主张 {b['raw']} 在合同无出处" for b in bad)
                + "；" + str(obs.get("comment") or ""))
            ledger.append({"segment": obs.get("segment"),
                           "claims": [b["raw"] for b in bad]})
        out.append(obs)
    return out, ledger
