# -*- coding: utf-8 -*-
"""前端 owned_workspace.js 冒烟测试（stub DOM，零 npm 依赖）。

背景（#201 P1 实证，2026-12-22）：renderMissingClausesSection 函数内裸引
box（声明在另一函数作用域），带缺失条款章节的详情页一进该函数即抛
ReferenceError，整页渲染中断——前端无测试网是真实风险面（测试线批示立项）。

两层设计（node 系统解释器直接跑，项目不引入 npm/打包链）：
- L1 加载冒烟：完整 IIFE 在 any-stub 环境（可调用/可读写任意属性的
  Proxy 兜底）顶层执行一遍——捕获加载期错误（顶层接线、拼写错的全局引用）。
  页面脚本天然常驻语义，本地进程跑完必须显式 process.exit。
- L2 渲染冒烟：关键渲染函数按名提取（`function 名字 … \n  }` 两空格缩进
  约定），配可记录的 el() stub 执行+断言关键结构（标题文本/分组/徽章类名）。
  新渲染函数上线时在此文件加对应 test_ 用例。

局限（如实声明，不冒充全量）：函数体内对未声明标识符的引用只有在被
调用时才暴露，L1 兜不住——所以 L2 注册表必须覆盖每个新渲染函数；
作用域类 bug 的主网仍是 codex 评审+L2 提取执行，两层互补。
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="系统无 node，前端冒烟跳过")

ROOT = Path(__file__).resolve().parents[1]
JS_PATH = ROOT / "app" / "static" / "owned_workspace.js"

# ---------- L1：any-stub（容错一切，只为让 IIFE 完整跑一遍） ----------

_L1_RUNNER = r"""
// any(name)：可调用、可取任意属性、可赋值的万能兜底——L1 只求「跑完不炸」
function any(name) {
  const f = function () { return any(name + "()"); };
  return new Proxy(f, {
    get(t, p) {
      if (p === "then" || p === "catch") return undefined;  // 防 thenable 污染
      if (p === Symbol.toPrimitive) return () => "";
      if (p === "length") return 0;
      return any(name + "." + String(p));
    },
    set() { return true; },
    apply() { return any(name + "()"); },
  });
}
globalThis.window = globalThis;
globalThis.document = {
  getElementById: () => any("el"),
  createElement: () => any("el"),
  querySelector: () => any("el"),
  querySelectorAll: () => [],
  addEventListener: () => {},
};
globalThis.fetch = () => Promise.resolve({
  ok: true, status: 200,
  headers: { get: () => null },
  json: () => Promise.resolve({}),
});
globalThis.location = { href: "http://127.0.0.1:8000/" };
globalThis.FormData = class {};
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
try {
  Function(src)();
  console.log("L1 LOAD OK");
  process.exit(0);   // 页面脚本常驻语义，本地进程显式退出
} catch (e) {
  console.error("L1 LOAD FAILED:", e.constructor.name, e.message);
  process.exit(1);
}
"""

# ---------- L2：可记录 el() + 按名提取 ----------

_L2_PRELUDE = r"""
// el(tag)：可记录 children/textContent/className 的最小元素——L2 断言用
function el(tag) {
  const node = {
    tag, className: "", textContent: "", type: "", children: [],
    // renderToc 需要 classList/replaceChildren（审查树改造 2026-12-27）：
    // add/remove 记录到 node._classes 供断言「无目录时隐藏」
    classList: {
      add(c) { (node._classes = node._classes || new Set()).add(c); },
      remove(c) { if (node._classes) node._classes.delete(c); },
      toggle() {},
    },
    replaceChildren(...c) { node.children = c; },
    append(...c) { node.children.push(...c); },
  };
  return node;
}
globalThis.document = { createElement: el };
function extract(name) {
  const m = src.match(new RegExp("function " + name + "[\\s\\S]*?\\n  }"));
  if (!m) throw new Error("extract fail: " + name);
  return eval("(" + m[0].replace("function " + name, "function") + ")");
}
function fail(msg) { console.error("L2 FAIL: " + msg); process.exit(1); }
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
"""


def _run_node(script: str, js_path: Path = JS_PATH) -> str:
    assert NODE is not None  # pytestmark 已守卫；类型层面收窄
    # runner 写系统临时目录（P3 整改：仓库内落运行产物会污染 git status）
    with tempfile.TemporaryDirectory() as td:
        runner = Path(td) / "_frontend_smoke_runner.cjs"
        runner.write_text(script, encoding="utf-8")
        p = subprocess.run(
            [NODE, str(runner), str(js_path)],
            capture_output=True, text=True, encoding="utf-8",
            timeout=90, cwd=str(ROOT),
        )
    assert p.returncode == 0, f"node 冒烟失败（rc={p.returncode}）:\n{p.stderr[-3000:]}"
    return p.stdout


# ---------- L1 ----------

def test_l1_iife_loads_cleanly():
    """整个 IIFE 在 stub 环境顶层执行零异常（加载期错误一票打回）。"""
    out = _run_node(_L1_RUNNER)
    assert "L1 LOAD OK" in out


# ---------- L0：页面结构（卡 A 前端切片：补充要求输入框+报告区块） ----------

def test_upload_form_has_user_requirements_field():
    """上传表单必须有补充要求输入框：2000 字上限+placeholder 示例；详情页
    必须有用户补充要求区块容器（与 Word 报告区块同名的呈现结构）。"""
    html = (ROOT / "app" / "static" / "owned_workspace.html").read_text(encoding="utf-8")
    assert 'id="user-requirements"' in html, "上传表单缺补充要求输入框"
    assert "textarea" in html.split('id="user-requirements"')[0][-200:], "补充要求输入框必须是 textarea"
    assert 'maxlength="2000"' in html, "输入框必须带 2000 字上限"
    assert "placeholder" in html.split('id="user-requirements"')[1][:400], "输入框必须带示例 placeholder"
    assert 'id="user-requirements-block"' in html, "详情页缺用户补充要求区块容器"
    # 战略令第八节（测试线复核指令 2026-12-27）：区块必须在审查条目与 AI
    # 发现（#items、#capabilities）之后——「用户自己的部分」独立放后面
    assert html.find('id="items"') < html.find('id="capabilities"') < html.find('id="user-requirements-block"'), \
        "补充要求区块必须排在审查条目与 AI 发现之后"


# ---------- L2：关键渲染函数注册表（新渲染函数在此加用例） ----------

def test_l2_render_missing_clauses_section_full():
    """#199 章节渲染：标题计数/段折叠头/条目名/法律依据/红线与未找到徽章类名。"""
    script = _L2_PRELUDE + """
const fn = extract("renderMissingClausesSection");
const box = el("div");
fn({
  missing_clauses_section: {
    available: true, total: 2, redline_count: 1,
    groups: [{
      segment_name: "违约责任", count: 2,
      items: [
        { id: "a", name: "解除条款", status: "红线", note: "未见约定", law_ref: "民法典第563条" },
        { id: "b", name: "违约金", status: "未找到", note: "n2" },
      ],
    }],
  },
}, box);
const flat = JSON.stringify(box);
for (const t of [
  "签署前补齐清单（缺失 2 项，其中红线 1 项）",
  "违约责任：缺失 2 项", "解除条款", "法律依据：民法典第563条",
]) { if (!flat.includes(t)) fail("missing text " + t); }
if (!flat.includes("owned-card-redline")) fail("missing redline class");
if (!flat.includes("owned-card-notfound")) fail("missing notfound class");
console.log("L2 RENDER OK");
process.exit(0);
"""
    assert "L2 RENDER OK" in _run_node(script)


def test_l2_render_missing_clauses_section_guards():
    """防御面：无章节/不可用/无容器三种入参一律静默返回不抛错（#201 回归钉）。"""
    script = _L2_PRELUDE + """
const fn = extract("renderMissingClausesSection");
fn({}, undefined);                                                  // 无 ai 数据
fn({ missing_clauses_section: { available: false } }, undefined);   // 章节不可用
fn({ missing_clauses_section: { available: true, total: 1, groups: [] } }, undefined);  // 无容器（#201 回归）
console.log("L2 GUARDS OK");
process.exit(0);
"""
    assert "L2 GUARDS OK" in _run_node(script)


# ---------- L2：审查树骨架（战略令第八节，2026-12-27 切片） ----------

def test_l2_build_review_tree_grouping():
    """分级分类两视图：按风险等级（风险优先+计数）/按合同段落（条款标题归组）。"""
    script = _L2_PRELUDE + """
globalThis.CSS = { escape: (s) => s };   // Node 无 CSS 全局，条目 id 均为安全字符
const fn = extract("buildReviewTree");
const data = {
  clause_index: { clauses: [
    { id: "c01", heading: "保密条款", start: 0, end: 10 },
    { id: "c02", heading: "违约责任", start: 10, end: 20 },
  ] },
  items: [
    { id: "a1", name: "保密范围", status: "红线", primary_clause_id: "c01" },
    { id: "a2", name: "违约金", status: "需关注", primary_clause_id: "c02" },
    { id: "a3", name: "交付时间", status: "红线", clause_ids: ["c02"] },
    { id: "a4", name: "争议解决", status: "通过" },
    { id: "a5", name: "不可抗力", status: "已争议撤回" },
  ],
};
const sections = fn(data);
if (sections.length !== 2) fail("expect 2 views, got " + sections.length);
const [risk, clause] = sections;
if (risk.label !== "按风险等级" || clause.label !== "按合同段落") fail("view labels");
// 风险优先：红线组在最前、含计数；未列档位归固定「其他」组（测试线复核：
// 组名不得冒充第一条的状态）
if (risk.children[0].label !== "红线（2）") fail("risk first group: " + risk.children[0].label);
if (risk.children[1].label !== "需关注（1）") fail("risk second group");
const otherGroup = risk.children[risk.children.length - 1];
if (otherGroup.label !== "其他（1）") fail("unlisted status fallback");
if (risk.children.reduce((n, g) => n + g.children.length, 0) !== 5) fail("risk leaf total lost");
// 段落归组：primary_clause_id→标题；未定位条款兜底一组
if (clause.children[0].label !== "保密条款（1）") fail("clause heading group");
const unlocated = clause.children[clause.children.length - 1];
if (unlocated.label !== "未定位条款（2）") fail("unlocated fallback");
if (unlocated.children[0].label !== "通过 争议解决") fail("leaf label");
// 叶子锚点可定位条目卡片（选择器与条目卡片 data-item-id 契合）
if (risk.children[0].children[0].anchor !== '.owned-item[data-item-id="a1"]') fail("leaf anchor");
console.log("L2 TREE GROUPING OK");
process.exit(0);
"""
    assert "L2 TREE GROUPING OK" in _run_node(script)


def test_l2_review_tree_same_heading_and_other_group():
    """回归（测试线复核 2026-12-27）：①同标题不同条款不并组且锚点各跳各的；
    ②混合未列档位条目全部进固定「其他」组。"""
    script = _L2_PRELUDE + """
globalThis.CSS = { escape: (s) => s };
const fn = extract("buildReviewTree");
// ① 同标题「保密条款」挂在 c01/c07 两个条款编号上——按编号归组必须成两组
const data = {
  clause_index: { clauses: [
    { id: "c01", heading: "保密条款", start: 0, end: 10 },
    { id: "c07", heading: "保密条款", start: 40, end: 60 },
  ] },
  items: [
    { id: "a1", name: "保密范围", status: "需关注", primary_clause_id: "c01" },
    { id: "a2", name: "保密期限", status: "需关注", primary_clause_id: "c07" },
  ],
};
const clauseView = fn(data)[1];
if (clauseView.children.length !== 2) fail("same-heading clauses must not merge");
const [g1, g2] = clauseView.children;
if (!g1.label.includes("c01") || !g2.label.includes("c07")) fail("duplicated heading needs clause id: " + g1.label + " / " + g2.label);
if (g1.anchor !== '.owned-item[data-item-id="a1"]') fail("group1 anchor");
if (g2.anchor !== '.owned-item[data-item-id="a2"]') fail("group2 anchor");
// ② 未列档位混合（已争议撤回+任意旧值）→ 一组，组名固定「其他」+计数正确
const mixed = fn({ items: [
  { id: "b1", name: "甲", status: "已争议撤回" },
  { id: "b2", name: "乙", status: "已争议撤回" },
  { id: "b3", name: "丙", status: "神秘旧档位" },
] })[0];
if (mixed.children.length !== 1) fail("unlisted statuses must be one group");
if (mixed.children[0].label !== "其他（3）") fail("other group label: " + mixed.children[0].label);
if (mixed.children[0].children.length !== 3) fail("other group leaves");
console.log("L2 TREE REGRESSION OK");
process.exit(0);
"""
    assert "L2 TREE REGRESSION OK" in _run_node(script)


def test_l2_build_review_tree_guards():
    """防御面：无条目回空；有条款索引无条目坐标→全部归「未定位条款」不抛错。"""
    script = _L2_PRELUDE + """
globalThis.CSS = { escape: (s) => s };
const fn = extract("buildReviewTree");
if (fn({}).length !== 0) fail("no data");
if (fn({ items: [] }).length !== 0) fail("empty items");
if (fn({ items: [{ name: "x" }] }).length !== 0) fail("item without id filtered");
const only = fn({ items: [
  { id: "a", name: "甲", status: "需关注" },
  { id: "b", name: "乙", status: "需关注", primary_clause_id: "c99" },  // 索引里没有的条款 id
] });
const clauseView = only[1];
// 按编号归组：无坐标条目归「未定位条款」；有编号但索引缺标题的条目独立成组、
// 组名回退用编号显示（不得与无坐标条目并组）
if (clauseView.children.length !== 2) fail("expect 2 groups");
if (clauseView.children[0].label !== "未定位条款（1）") fail("unlocated group: " + clauseView.children[0].label);
if (clauseView.children[1].label !== "c99（1）") fail("id-only group: " + clauseView.children[1].label);
console.log("L2 TREE GUARDS OK");
process.exit(0);
"""
    assert "L2 TREE GUARDS OK" in _run_node(script)


def test_l2_render_toc_three_levels():
    """renderToc 三级树渲染：分组叶子（owned-toc-leaf）+点击接线到 jumpToSelector。"""
    script = _L2_PRELUDE + """
const jumps = [];
globalThis.jumpToSelector = (s) => jumps.push(s);
globalThis.capEl = (tag, cls, text) => {   // 与生产 capEl(tag, cls, text) 同形
  const n = el(tag); if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
};
globalThis.$ = () => toc;
globalThis.actionButton = (label, cls, handler) => {
  const b = el("button"); b.className = cls; b.textContent = label;
  b._label = label; b.click = () => handler();
  return b;
};
const toc = el("nav");
const fn = extract("renderToc");
fn([{
  label: "按风险等级", anchor: "#items",
  children: [{
    label: "红线（1）", anchor: '.owned-item[data-item-id="a1"]',
    children: [{ label: "红线 保密范围", anchor: '.owned-item[data-item-id="a1"]' }],
  }],
}]);
const flat = JSON.stringify(toc, (k, v) => v instanceof Set ? [...v] : v);
for (const t of ["本页目录", "按风险等级", "红线（1）", "红线 保密范围", "owned-toc-leaf"]) {
  if (!flat.includes(t)) fail("missing " + t);
}
if (toc._classes && toc._classes.has("hidden")) fail("toc should be visible");
// 点击叶子 → 定位到条目卡片锚点
const leafLi = toc.children.find((n) => n.className === "owned-toc-list")
  .children.find((n) => n.className === "owned-toc-section")
  .children.find((n) => n.className === "owned-toc-list")
  .children.find((n) => n.className === "owned-toc-child");
const leafUl = leafLi.children.find((n) => n.className === "owned-toc-list");
const leafBtn = leafUl.children.find((n) => n.className === "owned-toc-leaf").children[0];
leafBtn.click();
if (jumps.length !== 1 || jumps[0] !== '.owned-item[data-item-id="a1"]') fail("leaf click jump");
// 空目录：隐藏不抛错（原有行为回归钉）
const hidden = el("nav");
globalThis.$ = () => hidden;
fn([]);
if (!hidden._classes || !hidden._classes.has("hidden")) fail("empty toc should hide");
console.log("L2 TOC THREE LEVELS OK");
process.exit(0);
"""
    assert "L2 TOC THREE LEVELS OK" in _run_node(script)


# ---------- L2：用户补充要求（卡 A 前端切片，2026-12-27） ----------

def test_l2_user_requirements_length_precheck():
    """长度预检与后端 422 口径一致：2000 字放行、2001 字硬拒且提示带上限。"""
    script = _L2_PRELUDE + """
globalThis.str = (v) => (typeof v === "string" ? v : "");
const fn = extract("userRequirementsError");
if (fn("") !== "") fail("empty must pass");
if (fn("无") !== "") fail("none marker must pass");
if (fn("字".repeat(2000)) !== "") fail("2000 exactly must pass");
const err = fn("字".repeat(2001));
if (!err || err.indexOf("2000") < 0 || err.indexOf("2001") < 0) fail("over-limit message: " + err);
console.log("L2 USER REQ PRECHECK OK");
process.exit(0);
"""
    assert "L2 USER REQ PRECHECK OK" in _run_node(script)


def test_l2_render_user_requirements_three_states():
    """区块三态（2026-12-27 测试线复核整改：收结论改消费详情接口下发的
    user_requirements_conclusions——与 Word 报告共用后端同一纯函数，页面
    不另写扫描）：①「无」显式标注且不收结论，「无」+重审沿用合成一句
    （与 Word 同口径）；②有要求+沿用标注+收带标记评语（bbu 二复核：标记
    保留不删，小标题如实叫「含补充要求标记的评语」）；③评语缺失降级明示
    一句话，不静默留白。"""
    script = _L2_PRELUDE + """
globalThis.str = (v) => (typeof v === "string" ? v : "");
const shown = [];
globalThis.show = (id, yes) => shown.push([id, yes]);
const fn = extract("renderUserRequirements");
// 态①a：「无」（无沿用）——即使误发了评语数组也不收
const box1 = el("section");
globalThis.$ = () => box1;
fn({ user_requirements: "无", status: "done",
  user_requirements_conclusions: [{ name: "违约责任", comment: "违约金过高" }] });
let flat = JSON.stringify(box1);
if (!flat.includes("用户补充要求")) fail("block title");
const textNode1 = box1.children.find((n) => n.className === "owned-user-req-text");
if (!textNode1 || textNode1.textContent !== "无") fail("none-state explicit label");
if (flat.includes("违约金过高")) fail("none-state must not collect conclusions");
if (flat.includes("未能就补充要求给出结论")) fail("none-state must not show degraded line");
if (flat.includes("沿用")) fail("none-state no carryover note");
// 态①b：「无」+重审沿用 → 合成一句，与 Word 报告同口径（bbu 二复核②）
const box1b = el("section");
globalThis.$ = () => box1b;
fn({ user_requirements: "无", user_requirements_carryover: true, status: "done",
  user_requirements_conclusions: [] });
const textNode1b = box1b.children.find((n) => n.className === "owned-user-req-text");
if (!textNode1b || textNode1b.textContent !== "无（本次重审沿用原补充要求）") {
  fail("none+carryover combined label: " + (textNode1b && textNode1b.textContent));
}
// 态②：有要求+沿用标注+收带标记评语（标记保留，小标题不伪称结论）
const box2 = el("section");
globalThis.$ = () => box2;
fn({ user_requirements: "重点核查质保期", user_requirements_carryover: true, status: "done",
  user_requirements_conclusions: [
    { name: "质量验收", comment: "【应补充要求】质保期 12 个月短于常见 24 个月" }] });
flat = JSON.stringify(box2);
if (!flat.includes("重点核查质保期")) fail("requirement raw text");
if (!flat.includes("（本次重审沿用原补充要求，未作修改）")) fail("carryover note");
if (!flat.includes("质量验收") || !flat.includes("质保期 12 个月")) fail("collected comment (name+text)");
if (!flat.includes("【应补充要求】")) fail("marker must be kept in display text (bbu)");
if (!flat.includes("含补充要求标记的评语：")) fail("subtitle wording (not called conclusions)");
if (!flat.includes("owned-user-req-conclusion")) fail("comment element class");
// 态③a：评语缺失（评分卡不可用/评语无标记时后端都下发空数组）
const box3 = el("section");
globalThis.$ = () => box3;
fn({ user_requirements: "重点核查质保期", status: "done", user_requirements_conclusions: [] });
if (!JSON.stringify(box3).includes("本次模型未能就补充要求给出结论")) fail("degraded line (empty conclusions)");
// 态③b：字段缺失（旧详情形态防御）
const box4 = el("section");
globalThis.$ = () => box4;
fn({ user_requirements: "重点核查质保期", status: "done" });
if (!JSON.stringify(box4).includes("本次模型未能就补充要求给出结论")) fail("degraded line (missing field)");
// 防御面：坏形态条目过滤/空数据/未终态不下降级断言
const box5 = el("section");
globalThis.$ = () => box5;
fn({});
fn({ user_requirements: "重点核查质保期", status: "processing",
  user_requirements_conclusions: [{ name: "x", comment: "" }, null, "junk"] });
if (JSON.stringify(box5).includes("本次模型未能就补充要求给出结论")) fail("processing must not claim degraded");
const box6 = el("section");
globalThis.$ = () => box6;
fn({ user_requirements: "重点核查质保期", status: "done",
  user_requirements_conclusions: [{ name: "x", comment: "" }, null, "junk"] });
if (!JSON.stringify(box6).includes("本次模型未能就补充要求给出结论")) fail("junk entries must degrade, not crash");
if (!shown.some(([id, yes]) => id === "user-requirements-block" && yes)) fail("block must be shown");
console.log("L2 USER REQ RENDER OK");
process.exit(0);
"""
    assert "L2 USER REQ RENDER OK" in _run_node(script)
