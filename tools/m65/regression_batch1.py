"""F-1/F-2 施工批1 · 17 份真实合同规则层回归（合并门禁）。

用法：python -X utf8 tools/m65/regression_batch1.py [--out docs/m65/batch1-regression.json]

退出码即门禁（外审验收整改：回归报告是证据，非零退出码才是门禁）：
- 0：17 份全跑通、基线覆盖完整、靶向四项之外零翻转
- 1：基线覆盖缺文件 / 靶向四项之外出现任何翻转（零回退红线击穿）

口径（金标裁决 v2，docs/m65/f12-golden-ruling.md）：
- F-1：payment/term 漏报逐份定性（未找到剩余数如实点名，真缺失/空白模板
  挂老钱复核，不写死清零目标）
- F-2：breach 对等豁免应翻转，真单方必须保留
- F-4：signature 盖章+落款行应翻转，纯盖章孤行必须保留
- 零回退：payment/term/breach/signature 四项之外的任何 item 状态翻转 = 红线

靶向四项的状态变化属于本批授权范围（人工对照金标裁决逐份定性）；
其余 item（含 payment/breach/signature）必须逐项等于施工前快照（pre-p2-snapshot.json）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.services.checklist import run_checklist  # noqa: E402
from tools.m65.analyze_f12 import _full_text  # noqa: E402

# 17 份官方语料是本批回归的固定盘点（金标裁决材料集）；新增合同必须
# 显式改这个数并同步 run1/run2 基线——防「悄悄少了合同也全绿」
EXPECTED_CONTRACTS = 17
# P2 锚定精确白名单（用户补充⑤）：基准=施工前快照（pre-p2-snapshot.json，
# d575a10）——term 整体放行太宽，写死到「哪份合同的哪个项允许从什么翻成什么」。
# 7 份均经老钱口径验尸实锤为「标签在、值空白」的范本留白（spec-p2 §一改账）：
# school=「自生效之日起＿年」、construction=「工期总日历＿天」、energy=服务期限栏
# 空白、food=「供货服务期＿年」、raw-milk=「履行期限＿年＿月＿日」、
# work-contract=承揽交付期限表格空白、mandate=「委托期限 自＿年＿月＿日至＿年＿月＿日止」。
# （gov 不在列：批1 时已修正为未找到，快照中即是，P2 无翻转——外审二轮勘正）
# 其余 10 份 term 与所有非期限项必须逐项等于快照。
#
# 【P2 term 授权已被 T1a 覆盖（2026-12-24）】上列 7 条「通过→未找到」是 P2
# 锚定批的授权终态；T1a blank 升档（YAML need_attention + require_hit_type:
# [blank]）把「标签在、值空白」从不可见的未找到升为需关注——下方 T1a 段
# 按新终态重新授权，此处保留 P2 历史注记不再单列（终态以最新授权为准）。
AUTHORIZED_FLIPS = frozenset({
    # ===== T1a 词表扩容（老钱终判 P1-1，PR #220）=====
    # 改了什么：① blank 档升需关注（「条款结构在场、日期留白」≠「未找到」，
    # 老钱三分法）② matcher 标签族扩容（有效期至/托管期/起始日期/完成日期）
    # ③ 采购 term 援引式 pass 等价（一年一签/期限与招投标文件保持一致）；
    # ④ governing_law 援引式 pass 等价（援引《中华人民共和国××法》+境内争议
    # 解决，all_of 两要素）；⑤ NDA agreement_term 起止锚定式正则。
    # 为什么/依据：老钱终判 P1-1（2026-12-23 意见书三分法，词表漏识全靠
    # 异议层救回的复验结论）；每条翻转 2026-12-24 逐卷验尸：
    # · term 通过→需关注 ×7（P2 七卷范本留白，老钱 P2 验尸原注记继续有效：
    #   school=履行期自生效之日起＿年、construction=工期总日历＿天、
    #   energy=托管期为：＿＿、food=供货服务期＿年+两套期限并存起止日未
    #   确定、raw-milk=履行期限＿年＿月＿日、work-contract=交付期限表格空白、
    #   mandate=委托期限 自＿年＿月＿日至＿日止）——blank 升档收紧向，
    #   引语见 docs/m65/mc 通道无关；食材卷援引条款本身「一年一签，即＿年
    #   ＿月＿日」亦空格占位，两级设计（纯援引式→通过；援引式+留白表单→
    #   需关注）由 tests/test_t1a_lexicon_expansion.py 冻结。
    # · term 未找到→需关注 ×2：gov=「起始日期：＿年＿月＿日，完成日期：＿年
    #   ＿月＿日」、data-processing=「有效期至＿年＿月＿日止」——新标签命中
    #   空白表单栏，此前不可见（未找到），升档真检出。
    # · governing_law 需关注→通过 ×5：main 词表漏识假阳性修复——五卷正文
    #   《中华人民共和国××法》援引+仲裁委员会/人民法院条款俱全（school/food/
    #   energy/raw-milk/data-processing 逐卷 hits 实证），main 侧 hits=[] 判
    #   「未找到适用法律条款」属假警报；T1a all_of 两要素同证后正确检出。
    #   放松向但证据在场=三态修正，非遗漏。
    # · agreement_term 未找到→通过 ×2（trade-secret/business-cooperation NDA）：
    #   起止锚定式正则命中「本协议签订之日起…年止」真实条款（原文逐字验证）。
    ("school-uniform-procurement-guangzhou.docx", "term", "通过", "需关注"),
    ("construction-work-contract-2017.docx", "term", "通过", "需关注"),
    ("energy-hosting-service-2026.docx", "term", "通过", "需关注"),
    ("food-procurement-xinjiang-2025.docx", "term", "通过", "需关注"),
    ("raw-milk-purchase-2016.docx", "term", "通过", "需关注"),
    ("work-contract-gf-2000.docx", "term", "通过", "需关注"),
    ("mandate-contract-samr-2025.docx", "term", "通过", "需关注"),
    ("gov-procurement-goods-mof-2024.docx", "term", "未找到", "需关注"),
    ("data-processing-service-2025.docx", "term", "未找到", "需关注"),
    ("school-uniform-procurement-guangzhou.docx", "governing_law", "需关注", "通过"),
    ("food-procurement-xinjiang-2025.docx", "governing_law", "需关注", "通过"),
    ("energy-hosting-service-2026.docx", "governing_law", "需关注", "通过"),
    ("raw-milk-purchase-2016.docx", "governing_law", "需关注", "通过"),
    ("data-processing-service-2025.docx", "governing_law", "需关注", "通过"),
    # F3 留白≠已约定（老钱 2026-12-25 签认，终态覆盖 T1a 授权）：两 NDA 卷
    # 期限原文即「后   年止」空格留白（trade-secret=解除或者终止劳动关系后、
    # business=终止谈判或合作后）——T1a 宽松正则判通过属留白放行缺陷面；
    # F3 显式数字类修复后正确落需关注（期限在场+年数留白，人工补全）
    ("trade-secret-nda-guangdong.docx", "agreement_term", "未找到", "需关注"),
    ("business-cooperation-nda-guangdong.docx", "agreement_term", "未找到", "需关注"),
    # A3 标的语义域词表落地（docs/spec-a3-subject-matter-lexicon.md）：
    # 11 词 pass 扩展的 6 份授权翻转（预估 4 份、实跑 6 份——多出 2 份已
    # 逐字验尸：raw-milk 命中质量标准条款本体；data-processing 命中变更
    # 条款引用，existence 级可接受记观察）
    ("food-procurement-xinjiang-2025.docx", "subject_matter", "未找到", "通过"),
    ("agri-produce-sale-samr-2025.docx", "subject_matter", "未找到", "通过"),
    ("data-processing-service-2025.docx", "subject_matter", "未找到", "通过"),
    ("energy-hosting-service-2026.docx", "subject_matter", "未找到", "通过"),
    ("raw-milk-purchase-2016.docx", "subject_matter", "未找到", "通过"),
    ("work-contract-gf-2000.docx", "subject_matter", "未找到", "通过"),
    # 租赁保密四态回填（老钱裁定残-1 + 设计稿 v0.1，PR #140）：租赁 checklist
    # 新增第 15 项 confidentiality，快照（d575a10）无此项 → was=None 的新增判定
    # 四条。逐字验尸：house-lease=GF-2025-2614 官方范本第十二条（义务句完整，
    # 与回放卷 1 同款）；zhejiang-vehicle=甲乙双向「对所知悉的对方信息承担
    # 保密义务」（实质义务，非洗白）；equipment-lease（GF-2000）与
    # shanghai-residential（2014）=signal_gate 词族零命中→本类不适用（防封顶
    # 冤案特化）。既有 14 项零翻转另由 tests/test_lease_confidentiality_backfill
    # 冻结基线（33 份 436 行）锁定。
    ("house-lease-gf-2025-2614.docx", "confidentiality", None, "通过"),
    ("zhejiang-vehicle-lease-2024.docx", "confidentiality", None, "通过"),
    ("equipment-lease-construction-2000.docx", "confidentiality", None, "本类不适用"),
    ("shanghai-residential-lease-2014.docx", "confidentiality", None, "本类不适用"),
    # P0-1 存在性兜底（盲测整改 PRD，PR #188）：existence_fallback 全文检索
    # 兜底升「需关注」交人工复核——6 份授权翻转逐字验尸（2026-12-21）：
    # cement=正文「9．违约责任：」+落款签字栏俱在（承揽卷病灶卷）；gov-
    # procurement=「单位名称（公章或合同章）/法定代表人或其委托代理人（签章）」
    # 签署栏俱全（盲测点名的「签署栏在眼皮底下判未找到」）；work-contract=
    # 第十二条违约责任+第十条定作人解除权俱在；raw-milk=第八条变更和解除俱在。
    # 方向全部升档（fail-safe），无通过→需关注 误伤；老钱同尺复判为最终验收。
    ("cement-sale-gf-2008.docx", "breach", "未找到", "需关注"),
    ("cement-sale-gf-2008.docx", "signature", "未找到", "需关注"),
    ("gov-procurement-goods-mof-2024.docx", "signature", "未找到", "需关注"),
    ("raw-milk-purchase-2016.docx", "termination", "未找到", "需关注"),
    ("work-contract-gf-2000.docx", "breach", "未找到", "需关注"),
    ("work-contract-gf-2000.docx", "termination", "未找到", "需关注"),
    # C4 复判缺口（老钱处置①）：签署兜底词表补表格化措辞（（章/授权代表/
    # 法定代表人）——work-contract 签署栏「定作人（章）： 住所： 法定代表人：
    # 委托代理人：」俱全（2026-12-22 逐字验尸），未找到→需关注升档交人工复核。
    ("work-contract-gf-2000.docx", "signature", "未找到", "需关注"),
})


def _baseline() -> dict[str, dict[str, str]]:
    """run1+run2 合并为修复前基线：file -> {item_id: status}。"""
    base: dict[str, dict[str, str]] = {}
    for run in ("run1", "run2"):
        d = json.loads((ROOT / "docs" / "m65" / f"{run}.json").read_text(encoding="utf-8"))
        for c in d["contracts"]:
            base[c["file"]] = {i["id"]: i["status"] for i in c.get("items_detail") or []}
    return base


def _load_manifest() -> dict[str, str]:
    """语料盘点（测试通过 monkeypatch 本函数模拟盘点漂移）。"""
    return json.loads((ROOT / "fixtures-real" / "manifest.json").read_text(encoding="utf-8"))


def _load_snapshot() -> dict:
    """施工前快照（外审 PR #94 修复卡①：来源 d575a10，含合同文件哈希）。"""
    return json.loads((ROOT / "docs" / "m65" / "pre-p2-snapshot.json").read_text(encoding="utf-8"))


def _check_mc_snapshot(mc_live: dict, snap_path, init_mc_snapshot: bool) -> int:
    """mc 独立行为基线守卫（可单测）：在册零容忍翻转；缺席拒绝；
    显式 init 建档。返回 0=通过。"""
    from pathlib import Path
    snap_path = Path(snap_path)
    if snap_path.exists():
        mc_snap = json.loads(snap_path.read_text(encoding="utf-8"))
        mc_drift = [f for f in mc_live if mc_snap.get(f) != mc_live[f]]
        if mc_drift:
            print(f"🔴 mc 行为基线翻转（独立零容忍）: {mc_drift}")
            return 1
        return 0
    if init_mc_snapshot:
        snap_path.parent.mkdir(parents=True, exist_ok=True)
        snap_path.write_text(
            json.dumps(mc_live, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"🟡 mc 行为快照显式建档 {snap_path.name}（{len(mc_live)} 卷）——送老钱追认")
        return 0
    print("🔴 mc 行为快照缺失——默认拒绝通过；确需建档请用 --init-mc-snapshot 并单独送审")
    return 1


def run_regression(out_path: str | None, live_override: dict[str, dict[str, str]] | None = None,
                   init_mc_snapshot: bool = False) -> tuple[int, dict]:
    """跑全量回归，返回 (退出码, 报告对象)。

    live_override（仅测试注入）：跳过引擎实跑，直接采用给定 live 状态——
    守门员测试用它在 payment/breach/signature 上人为注入变化。"""
    manifest = _load_manifest()
    if len(manifest) != EXPECTED_CONTRACTS:
        print(f"🔴 回归合同数 {len(manifest)} ≠ 固定盘点 {EXPECTED_CONTRACTS}"
              f"——盘点变化必须显式更新 EXPECTED_CONTRACTS 并同步基线")
        return 1, {}
    base = _baseline()
    missing = sorted(set(manifest) - set(base))
    if missing:
        print(f"🔴 基线覆盖缺失（run1/run2 无这些文件的基线）: {missing}")
        return 1, {}
    # 施工前快照（外审 PR #94 修复卡①③）：门禁逐项基准——payment/breach/
    # signature 与全部其他项必须逐项等于快照，唯一例外=AUTHORIZED_FLIPS 四元组
    snapshot = _load_snapshot()
    if snapshot.get("source_commit") != "d575a10":
        print(f"🔴 快照来源提交 {snapshot.get('source_commit')} ≠ d575a10（快照被换，不可信）")
        return 1, {}

    rows: list[dict] = []
    flipped_non_target = 0
    mc_total = 0
    authorized_seen: set[tuple[str, str, str | None, str | None]] = set()
    for fname, category in manifest.items():
        mc_notes = 0
        mc_states: dict[str, str] = {}
        if live_override is not None:
            now = live_override[fname]
            note = ""
        else:
            text = _full_text(ROOT / "fixtures-real", fname)
            result = run_checklist(text, category)
            # P2-2（128 条翻转验尸结论 2026-12-22）：mc 注记=新维度（缺失→未找到），
            # 非规则行为回归——从靶外红线分离，mc 自己的行为回归等扣分切闸时
            # 随显性呈现 PR 走独立翻转验尸；规则条目照旧逐项等于快照零容忍
            now = {i["id"]: i["status"] for i in result["items"]
                   if i.get("tag_source") != "missing_clause"}
            mc_items = [i for i in result["items"]
                        if i.get("tag_source") == "missing_clause"]
            mc_notes = len(mc_items)
            # P2-7 整改：mc 只报数量锁不住「同数换行为」——按 ID+状态逐卷留账，
            # 快照在册后对 mc 也零容忍（mc 行为回归在此独立把关）
            mc_states = {i["id"]: i["status"] for i in mc_items}
            note = next((i.get("note") or "" for i in result["items"]
                         if i["id"] == "breach"), "")
        # 合同文件指纹（防语料漂移——快照针对的原文变了，快照对照即失效）
        cur_sha = hashlib.sha256((ROOT / "fixtures-real" / fname).read_bytes()).hexdigest()
        if cur_sha != snapshot["contracts"][fname]["file_sha256"]:
            print(f"🔴 {fname} 文件指纹与快照不一致——语料被改动，快照对照失效")
            return 1, {}
        old = snapshot["contracts"][fname]["status_map"]
        # 键取快照∪当前的并集（外审 PR #92 销项：防删/改名键漏计）
        diffs = {k: (old.get(k), now.get(k))
                 for k in old.keys() | now.keys() if old.get(k) != now.get(k)}
        extra = {}
        for k, v in diffs.items():
            quad = (fname, k, v[0], v[1])
            # P2 唯一例外：白名单四元组；payment/breach/signature 及全部其他项
            # 一律逐项等于快照（外审 PR #94 修复卡③）
            if quad in AUTHORIZED_FLIPS:
                authorized_seen.add(quad)
            else:
                extra[k] = v
        flipped_non_target += len(extra)
        mc_total += mc_notes
        rows.append({
            "file": fname, "category": category,
            "diffs": {k: {"was": v[0], "now": v[1]} for k, v in diffs.items()},
            "extra_flips": extra,
            "mc_notes": mc_notes,
            "mc_states": mc_states,
            "live": now,
            "breach_note": note,
        })

    # mc 独立行为基线（codex P2-N01 整改）：快照在册→逐卷逐 ID 比对零容忍；
    # 缺席→**非零退出**（防误删快照后当次行为自动登记成新参考答案）；
    # 建档/更新只走显式 --init-mc-snapshot 并经单独人工审查确认。
    # live_override（沙箱态/测试注入）不落账不比对
    if live_override is None:
        rc = _check_mc_snapshot({r["file"]: r["mc_states"] for r in rows},
                                ROOT / "docs" / "m65" / "mc-snapshot.json",
                                init_mc_snapshot)
        if rc:
            return rc, {}

    # live 全量汇总（小智娘 P2-1 整改：只数「翻转行」会把未翻转的持续
    # 未找到漏计成假 0；live 状态按当前判定全量取）
    live = {r["file"]: r["live"] for r in rows}
    pay_now = sorted(f for f, m in live.items() if m.get("payment") == "未找到")
    term_now = sorted(f for f, m in live.items() if m.get("term") == "未找到")
    breach_att = sorted(f for f, m in live.items() if m.get("breach") == "需关注")
    sig_att = sorted(f for f, m in live.items() if m.get("signature") == "需关注")
    print("=" * 70)
    print(f"payment 未找到（live 全量，待逐份定性）: {len(pay_now)} {pay_now}")
    print(f"term 未找到（live 全量，待逐份定性）: {len(term_now)} {term_now}")
    print(f"breach 需关注（live 全量）: {len(breach_att)} {breach_att}")
    print(f"signature 需关注（live 全量）: {len(sig_att)} {sig_att}")
    # mc 新维度计数（不计靶外红线，切闸时随显性呈现 PR 走独立翻转验尸）
    print(f"mc 注记（新维度，不计靶外红线）: {mc_total} 条 / {len(rows)} 卷")
    print("=" * 70)
    for r in rows:
        if r["diffs"]:
            print(f"\n◆ {r['file']}  [{r['category']}]")
            for k, v in r["diffs"].items():
                print(f"   {k}: {v['was']} -> {v['now']}")
    print("=" * 70)
    print(f"靶向四项之外翻转数（零回退红线，非 0 即退出码 1）: {flipped_non_target}")

    # 授权翻转正向断言（外审 P2 #94 销项③）：白名单翻转必须**确实发生**——
    # 只拦非法翻转的话，未来回归把四份合同改回「通过」会产生零 diff 溜过门禁。
    # live 现状必须等于授权的 now 状态（term=未找到）。
    live = {r["file"]: r["live"] for r in rows}
    authorize_fail = 0
    for fname, item_id, _was, now in sorted(AUTHORIZED_FLIPS):
        actual = live.get(fname, {}).get(item_id)
        if actual != now:
            authorize_fail += 1
            print(f"🔴 授权翻转缺失：{fname} {item_id} 现状 {actual} ≠ 授权终态 {now}"
                  f"（回归回退了锚定口径，门禁拦截）")
        else:
            print(f"✅ 授权翻转在场: {fname[:40]} {item_id} = {now}")
    flipped_non_target += authorize_fail
    # 总量审计（外审修复卡③）：实际授权翻转集合必须与白名单完全相等——
    # 既不许白名单外的翻转（上方已拦），也不许白名单内的翻转缺席（正向断言），
    # 两者合起来=「不多不少恰好这些改账」
    if authorized_seen != set(AUTHORIZED_FLIPS):
        print(f"🔴 授权翻转集合与白名单不相等：实际 {sorted(authorized_seen)}"
              f" ≠ 白名单 {sorted(AUTHORIZED_FLIPS)}")
        flipped_non_target += 1
    report = {"rows": rows, "flipped_non_target": flipped_non_target,
              "authorized_seen": sorted(authorized_seen)}
    if out_path:
        Path(out_path).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"明细已写 {out_path}")

    if flipped_non_target:
        print(f"🔴 零回退红线击穿：{flipped_non_target} 条靶向外翻转（见上方 extra_flips）"
              f"——须金标裁决追认后更新 AUTHORIZED_TARGET，或回退改动")
        return 1, report
    return 0, report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "m65" / "batch1-regression.json"))
    ap.add_argument("--init-mc-snapshot", action="store_true",
                    help="显式建档 mc 行为快照（须单独送审，不随常规回归）")
    args = ap.parse_args(argv)
    rc, _ = run_regression(args.out, init_mc_snapshot=args.init_mc_snapshot)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
