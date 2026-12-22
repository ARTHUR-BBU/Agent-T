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
