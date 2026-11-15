"""Offline pytest collect-list analysis; review artifact only; wired to nothing.

独立测试清单分析工具（M1 回归范围块）：输入由调用方**明确指定**的离
线 pytest `--collect-only` 文本**及其真实退出码**；只做解析/校验/统计。

诚实边界（逐条，不做冒充；独立复核定稿）：
- **completeness 无条件 ``unknown``**：仅凭「文本 + 退出码」**不能证
  明收集完整**——实测：模块级 pytest.skip 时退出码为 0（加 ``-rs``
  才显示 SKIPPED，不加甚至不显示）；故本工具**不产出任何
  ``proven_complete`` 类结论**，完整性只有将来接入可信结构化报告或
  预期模块清单才可能证明。compare 如实提供**事实字段**：
  ``exit_success``/``collection_errors_seen``/``module_skips_seen``/
  ``duplicates``/``unrecognized``/``node_sets_equal``，裁决属审查人；
- 清单**不是测试执行结果**：collect-only 只证明「可收集」，不证明任
  何测试通过/失败/行为；本工具不运行 pytest、不触网、不读写数据库
  、不访问真实合同/密钥；
- **退出码必须由调用方显式输入**（keyword-only，无默认值）——bool/
  非整数/未知取值（已知仅 0/2/5）一律 fail-closed 拒绝（不猜测
  pytest 语义）；``exit_success`` 只是事实字段，**不等于完整**；
- **先判收集错误/模块 skip 再判节点**（真实输出形状：错误标题为下划
  线包围的 ``ERROR collecting <path>``，可在行中；模块级 skip 为
  ``SKIPPED [n] <path>:<line>: <reason>``，**不加 -rs 时可能不显示**
  ——「未见」不证明「不存在」）；
- **节点整行语法受限**：仅「``.py`` 结尾路径 + ``::``」的行视为节点
  （真实 node id 形态）；任意含 ``::`` 的杂行进 unrecognized——不误
  当节点；
- 无法识别的行**不静默丢弃**：限量限长记入 ``unrecognized`` 供审查；
- 输入必须由调用方以**绝对路径**显式指定（无环境变量回退）；
- 零挂接：无路由、无服务依赖、不被任何生产模块导入；不写任何表。
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

_MAX_UNRECOGNIZED_LINES = 50
_MAX_UNRECOGNIZED_LEN = 200
_MAX_INPUT_BYTES = 10 * 1024 * 1024

# pytest --collect-only 的已知退出码（0=命令成功；2=收集期错误/中断；
# 5=未收集到任何测试）。未知取值 fail-closed 拒绝（不猜测语义）。
_COLLECT_EXIT_CODES: dict[int, str] = {
    0: "success",
    2: "errors_present",
    5: "no_tests_collected",
}


class ListAnalysisError(ValueError):
    """清单分析输入非法（路径/内容/退出码/预期集合）——fail-closed。"""


def analyze_collect_text(text: str, *, exit_code: int) -> dict[str, Any]:
    """解析离线收集文本（``exit_code`` 必须显式输入）。返回：

    - ``nodes``：去重排序后的 node id 列表（仅 ``.py::`` 形态整行）；
    - ``duplicates``：出现次数 >1 的 node id；
    - ``unproven``：**已见**的收集错误/模块级 skip（排序去重）；
    - 事实字段：``exit_code``/``exit_success``/``collection_errors_
      seen``/``module_skips_seen``/``unrecognized_total``——均为观测
      事实，**不构成完整性证明**（未见的错误/skip 无法排除）；
    - ``unrecognized``：无法识别的行（不静默丢弃）。"""
    if not isinstance(text, str):
        raise ListAnalysisError("清单输入必须是文本")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        raise ListAnalysisError("退出码必须显式提供为整数（fail-closed）")
    if exit_code not in _COLLECT_EXIT_CODES:
        raise ListAnalysisError(
            f"未知 pytest 退出码 {exit_code}（已知：{sorted(_COLLECT_EXIT_CODES)}）"
            "——fail-closed，不猜测语义")
    nodes: dict[str, int] = {}
    unproven: dict[str, str] = {}
    unrecognized: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        # ① 先判收集错误（真实形状：下划线包围的标题行）——优先于节点
        if "ERROR collecting" in line:
            path = line.split("ERROR collecting", 1)[1].strip()
            path = path.strip("_").strip()
            if path:
                unproven[path] = "collection_error"
            continue
        # ② 模块级 skip（真实形状：SKIPPED [n] <path>:<line>: <reason>）
        if line.startswith("SKIPPED"):
            body = line[len("SKIPPED"):].strip()
            if body.startswith("["):
                close = body.find("]")
                body = body[close + 1:].strip() if close != -1 else body
            head = body.split(": ", 1)[0].strip()  # "tests/x.py:12"
            path = head.rsplit(":", 1)[0].strip() if ":" in head else head
            if path:
                unproven[path] = "module_skip"
            continue
        # ③ 节点整行语法受限：".py" 结尾路径 + "::"（真实 node id 形态
        # ）；其余含 :: 的行不误当节点
        if "::" in line and line.split("::", 1)[0].endswith(".py"):
            nodes[line] = nodes.get(line, 0) + 1
            continue
        # 汇总/分隔行（逐形态白名单；其余一律 unrecognized 供审查）
        if ("collected in" in line or line.endswith("collected")
                or line.startswith("=") or line.startswith("_")
                or "no tests ran" in line):
            continue
        unrecognized.append(line[:_MAX_UNRECOGNIZED_LEN])
    duplicates = sorted(node for node, count in nodes.items() if count > 1)
    errors_seen = sum(1 for kind in unproven.values()
                      if kind == "collection_error")
    skips_seen = sum(1 for kind in unproven.values() if kind == "module_skip")
    return {
        "nodes": sorted(nodes),
        "duplicates": duplicates,
        "unproven": [{"path": path, "kind": kind}
                     for path, kind in sorted(unproven.items())],
        "exit_code": exit_code,
        "exit_success": exit_code == 0,
        "collection_errors_seen": errors_seen,
        "module_skips_seen": skips_seen,
        "unrecognized": unrecognized[:_MAX_UNRECOGNIZED_LINES],
        "unrecognized_total": len(unrecognized),
        "counts": {"node_lines": sum(nodes.values()),
                   "unique_nodes": len(nodes),
                   "unproven": len(unproven)},
    }


def compare_to_expected(analysis: dict[str, Any],
                        expected: list[str]) -> dict[str, Any]:
    """与预期集合比较：只报告**准确差异**与**事实字段**，不做裁决。

    ``completeness`` **无条件为 ``unknown``**——仅凭文本+退出码不能证
    明收集完整（模块级 skip 退出码可为 0 且不加 -rs 时不显示）；
    ``node_sets_equal`` 仅表示节点集合相同。完整性证明只有将来接入可
    信结构化报告或预期模块清单才可能实现（当前不实现虚假证明）。"""
    if not isinstance(expected, list):
        raise ListAnalysisError("预期集合必须为列表")
    for entry in expected:
        if not isinstance(entry, str) or "::" not in entry:
            raise ListAnalysisError(
                f"预期集合条目必须是含 :: 的 node id：{entry!r}")
    actual = set(analysis["nodes"])
    expected_set = set(expected)
    missing = sorted(expected_set - actual)
    added = sorted(actual - expected_set)
    return {
        "missing": missing,
        "added": added,
        "missing_count": len(missing),
        "added_count": len(added),
        "node_sets_equal": expected_set == actual,
        "completeness": "unknown",
        "facts": {
            "exit_success": analysis.get("exit_success"),
            "collection_errors_seen": analysis.get("collection_errors_seen"),
            "module_skips_seen": analysis.get("module_skips_seen"),
            "duplicates": analysis.get("duplicates"),
            "unrecognized_total": analysis.get("unrecognized_total"),
        },
        "unproven": analysis["unproven"],
    }


def list_fingerprint(nodes: list[str]) -> str:
    """集合指纹：去重排序后 sha256（与输入顺序无关）。**指纹只覆盖节
    点集合，不证明收集完整或测试行为**。"""
    canonical = "\n".join(sorted(set(nodes)))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def analyze_collect_file(path: Path, *, exit_code: int) -> dict[str, Any]:
    """读取调用方显式指定的离线清单文件并解析（绝对路径、存在、≤10MB
    ；退出码显式输入；无环境变量回退）。"""
    resolved = Path(path)
    if not resolved.is_absolute():
        raise ListAnalysisError("清单文件必须使用绝对路径（显式指定）")
    if not resolved.is_file():
        raise ListAnalysisError(f"清单文件不存在：{resolved}")
    if resolved.stat().st_size > _MAX_INPUT_BYTES:
        raise ListAnalysisError("清单文件超过 10MB 上限（疑似非收集文本）")
    return analyze_collect_text(resolved.read_text(encoding="utf-8",
                                                   errors="replace"),
                                exit_code=exit_code)
