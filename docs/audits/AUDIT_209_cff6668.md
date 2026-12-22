# 审计裁决：规则升级维护通路 upgrade-to-code（#209）

- **裁决**：PASSED（附一条热修闭环记录，见「过程补充」）
- **精确 SHA**：cff6668（合并提交）；热修分支 feat-rule-upgrade-to-code 8666f94→热修提交随合并更新
- **审计人**：codex（代码面，2 轮 4 发现全修）+ 测试线（实产面，生产实跑抓单点热修 1 起）
- **证据清单**：
  - CI：run 50996492057（88b134b）success；热修后 run 见分支最新
  - codex 线程：PRRT_…HZ0av（发布事件留痕 P1）+ PRRT_…HZ0a3（同字节版本复用 P2）均已修并 resolve
  - 实产验证：lease 品类 gen1→gen2 升级成功，sha 与交付单 MANIFEST 逐字节一致（测试线核验）
  - 热修（测试线生产实跑 P1）：request_id 硬编码+UNIQUE(actor_id,request_id) 致同代第二品类 503 → 透传调用方 request_id + 双品类连升回归钉死
- **残余风险与挂账**：
  - gen2 全四品类激活与三合一复验（mc 条数/generation=2/bias 双行）由测试线执行中，结果回传后本裁决覆盖面扩至全品类
  - upgrade 通路为维护通道，常规规则变更仍走候选沙箱流程

*首件示范（2026-12-23 定）：Heavy 级发布节点必产出本文件；格式见 CLAUDE.md 禁止事项条目。*
