# thinking 第五刀设计决策文档（v0.1 草案，A/B 读数待落地）

> 背景：work-contract objection parse_failed ×3 根因=推理模型思考链烧穿输出预算
> （16000 tokens 打满，正文被 length 掐成 2 字节碎片）。thinking disabled 已本地
> 验证治愈（同提示 finish=stop、767 tokens 完整 JSON）。A/B 门控已上线
> （OBJECTION_THINKING_DISABLED=1，随 #194 合并）。

## 一、决策树（A/B 五样读数落地后执行）

| 读数情形 | 裁定 |
|---|---|
| B 版 parse 成功率 > A 版 且 objection 质量无退化（条数/理由/误报三项持平或更好） | 第五刀落地：OBJECTION 默认 thinking disabled |
| B 版 parse 成功率 ≈ A 版（差异 <1 卷）且质量无退化 | 保持 A 版默认+保留开关（按卷级 flag 治理，不全局切） |
| B 版质量退化（理由变浅/误报升） | 不切默认；记录「思考链烧预算」卷清单，单独限流重试 |
| ce_gate_ledger 显示 B 版多救回候选卡 | 质量项权重上调，倾向切默认 |

## 二、切默认的落码形态（若裁定切）

1. `app/services/objection.py::_default_chat_fn`：env 门控反转为默认 disabled，
   env `OBJECTION_THINKING_ENABLED=1` 作为回退逃生门（灰度可逆）
2. 版本登记：NODE_MAX_OUTPUT_TOKENS objection 10000 维持不变（费用闸不放宽）
3. 账本口径：thinking disabled 的调用 provider/usage 照旧落账（llm_call_log）

## 三、回滚方案

env 逃生门一行即回 A 版行为；无 schema/存储变更，回滚零迁移。

## 四、风险登记

- thinking disabled 可能改变异议理由的论证深度（质量项 A/B 重点看 legal_reasoning 长度与引用准确性）
- flash/glm-5.2 两模型对 thinking 参数的接受度：zhipu OpenAI 兼容层已验证 glm-5.2；
  glm-5.3-flash 需 A/B 实测确认（不识别该参数时应报错或忽略——A/B 读数会暴露）
