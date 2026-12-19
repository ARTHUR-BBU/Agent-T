"""离线测试清单分析工具测试（合成输入=**真实 pytest 输出形状**；零生
产数据、零网络、零 pytest 运行、零数据库写入）。

形状依据独立复核实测（pytest --collect-only -q -rs，退出码 2）：
- 收集错误标题为**下划线包围**的 ``ERROR collecting <path>``；
- 模块级 skip 为 ``SKIPPED [n] <path>:<line>: <reason>``；
- 节点行为 ``<path>.py::<name>`` 整行；其余含 :: 行不得误当节点；
- **完整性不可证**：模块级 skip 退出码可为 0（不加 -rs 时不显示）——
  completeness 无条件 unknown，工具只提供事实字段。"""
from __future__ import annotations

from typing import Any

import pytest

from app.services.collect_list_analysis import (
    ListAnalysisError,
    analyze_collect_file,
    analyze_collect_text,
    compare_to_expected,
    list_fingerprint,
)


def test_real_shape_nodes_deduplicated_and_sorted() -> None:
    text = (
        "tests/test_a.py::test_one\n"
        "tests/test_b.py::test_two\n"
        "tests/test_a.py::test_one\n"  # 重复行
        "tests/test_a.py::test_param[case 1]\n"  # 参数化（含空格）
        "12 tests collected in 0.05s\n"  # 汇总行
    )
    analysis = analyze_collect_text(text, exit_code=0)
    assert analysis["nodes"] == [
        "tests/test_a.py::test_one",
        "tests/test_a.py::test_param[case 1]",
        "tests/test_b.py::test_two",
    ]
    assert analysis["duplicates"] == ["tests/test_a.py::test_one"]
    assert analysis["counts"]["node_lines"] == 4
    assert analysis["counts"]["unique_nodes"] == 3
    assert analysis["exit_code"] == 0
    assert analysis["exit_success"] is True  # 事实字段：命令成功≠收集完整
    assert analysis["collection_errors_seen"] == 0
    assert analysis["module_skips_seen"] == 0


def test_real_shape_collection_errors_and_module_skips() -> None:
    """真实形状（独立复核实测）：错误标题下划线包围且可在行中；skip 为
    SKIPPED [n] path:line:reason——先于节点判定，落 unproven；事实字
    段分别计数。"""
    text = (
        "_____________ ERROR collecting test_bad.py _____________\n"
        "Traceback 最深一行 :: 不是节点也不该误判\n"
        "SKIPPED [1] tests/test_frontend_e2e.py:8: 需要 pip install playwright\n"
        "tests/test_core.py::test_ok\n"
    )
    analysis = analyze_collect_text(text, exit_code=2)
    assert analysis["nodes"] == ["tests/test_core.py::test_ok"]
    assert analysis["unproven"] == [
        {"path": "test_bad.py", "kind": "collection_error"},
        {"path": "tests/test_frontend_e2e.py", "kind": "module_skip"},
    ]
    assert analysis["exit_code"] == 2
    assert analysis["exit_success"] is False
    assert analysis["collection_errors_seen"] == 1
    assert analysis["module_skips_seen"] == 1


def test_module_skip_exit0_still_unknown_completeness() -> None:
    """独立复现场景：1 正常测试 + 1 模块级 skip，退出码 **0**（加 -rs
    才见 SKIPPED）→ 事实字段如实计数，但 completeness **无条件
    unknown**——不得产出任何 proven_complete 结论。"""
    text = (
        "tests/test_ok.py::test_real\n"
        "SKIPPED [1] tests/test_skipped.py:8: 需要 pip install playwright\n"
        "1 test collected in 0.02s\n"
    )
    analysis = analyze_collect_text(text, exit_code=0)
    assert analysis["nodes"] == ["tests/test_ok.py::test_real"]
    assert analysis["exit_success"] is True
    assert analysis["module_skips_seen"] == 1
    report = compare_to_expected(analysis, ["tests/test_ok.py::test_real"])
    assert report["node_sets_equal"] is True
    assert report["completeness"] == "unknown"  # 集合相等也不得宣称完整


def test_module_skip_without_rs_not_shown_still_unknown() -> None:
    """不加 -rs 时 pytest 甚至不显示模块 skip（独立复核实测）：文本只
    有节点行、退出 0——「未见」不证明「不存在」，completeness 仍为
    unknown；module_skips_seen=0 只是观测事实。"""
    text = "tests/test_ok.py::test_real\n1 test collected in 0.02s\n"
    analysis = analyze_collect_text(text, exit_code=0)
    assert analysis["nodes"] == ["tests/test_ok.py::test_real"]
    assert analysis["exit_success"] is True
    assert analysis["module_skips_seen"] == 0  # 观测事实（不代表无 skip）
    report = compare_to_expected(analysis, ["tests/test_ok.py::test_real"])
    assert report["node_sets_equal"] is True
    assert report["completeness"] == "unknown"


def test_compare_reports_exact_missing_and_added() -> None:
    analysis = analyze_collect_text(
        "tests/test_a.py::test_one\ntests/test_c.py::test_new\n",
        exit_code=0)
    report = compare_to_expected(analysis, [
        "tests/test_a.py::test_one",
        "tests/test_b.py::test_gone",
    ])
    assert report["missing"] == ["tests/test_b.py::test_gone"]
    assert report["added"] == ["tests/test_c.py::test_new"]
    assert report["missing_count"] == 1 and report["added_count"] == 1
    assert report["node_sets_equal"] is False
    assert report["completeness"] == "unknown"

    same = compare_to_expected(
        analyze_collect_text("tests/test_a.py::test_one", exit_code=0),
        ["tests/test_a.py::test_one"])
    assert same["node_sets_equal"] is True
    assert same["completeness"] == "unknown"


def test_node_grammar_restricted_non_py_double_colon_rejected() -> None:
    """任意含 :: 的行不得误当节点：路径不以 .py 结尾 → unrecognized。"""
    text = (
        "tests/test_a.py::test_one\n"
        "README.md :: 伪节点行\n"
        "note: 区间 :: 另一伪节点\n"
    )
    analysis = analyze_collect_text(text, exit_code=0)
    assert analysis["nodes"] == ["tests/test_a.py::test_one"]
    assert analysis["unrecognized"] == ["README.md :: 伪节点行",
                                        "note: 区间 :: 另一伪节点"]


def test_compare_rejects_malformed_expected() -> None:
    analysis = analyze_collect_text("tests/test_a.py::test_one\n", exit_code=0)
    with pytest.raises(ListAnalysisError, match="node id"):
        compare_to_expected(analysis, ["tests/test_a.py 不是 node id"])
    malformed: Any = [123]
    with pytest.raises(ListAnalysisError):
        compare_to_expected(analysis, malformed)


def test_abnormal_content_reported_not_silently_dropped() -> None:
    text = (
        "12 tests collected in 0.05s\n"  # 汇总行：可忽略
        "完全无法识别的杂行内容\n"
        "另一条杂行\n"
    )
    analysis = analyze_collect_text(text, exit_code=0)
    assert analysis["nodes"] == []
    assert analysis["unrecognized"] == ["完全无法识别的杂行内容",
                                        "另一条杂行"]
    assert analysis["unrecognized_total"] == 2


def test_unrecognized_capped_but_total_accurate() -> None:
    text = "\n".join(f"杂行{i}" for i in range(60))
    analysis = analyze_collect_text(text, exit_code=0)
    assert len(analysis["unrecognized"]) == 50  # 限量
    assert analysis["unrecognized_total"] == 60  # 总量如实


def test_fingerprint_order_insensitive_and_set_sensitive() -> None:
    nodes = ["tests/test_a.py::test_one", "tests/test_b.py::test_two"]
    assert list_fingerprint(nodes) == list_fingerprint(list(reversed(nodes)))
    assert list_fingerprint(nodes) == list_fingerprint(nodes + nodes)  # 去重
    assert list_fingerprint(nodes) != list_fingerprint(nodes[:1])
    assert len(list_fingerprint(nodes)) == 64


def test_exit_code_fail_closed() -> None:
    text = "tests/test_a.py::test_one\n"
    with pytest.raises(TypeError):
        analyze_collect_text(text)  # type: ignore[call-arg]  # 缺显式退出码
    with pytest.raises(ListAnalysisError, match="必须显式提供为整数"):
        analyze_collect_text(text, exit_code=True)  # type: ignore[arg-type]
    for bad in (1, -1, 3):  # 未知取值 fail-closed（不猜测语义）
        with pytest.raises(ListAnalysisError, match="未知 pytest 退出码"):
            analyze_collect_text(text, exit_code=bad)


def test_file_input_requires_absolute_existing_path(tmp_path) -> None:
    with pytest.raises(ListAnalysisError, match="绝对路径"):
        analyze_collect_file("tests/relative-list.txt", exit_code=0)  # pyright: ignore[reportArgumentType]  # 负向用例：故意传 str，运行时断言 fail-fast
    with pytest.raises(ListAnalysisError, match="不存在"):
        analyze_collect_file(tmp_path / "missing.txt", exit_code=0)
    list_file = tmp_path / "collect.txt"
    list_file.write_text(
        "tests/test_a.py::test_one\n"
        "_____________ ERROR collecting test_broken.py _____________\n",
        encoding="utf-8")
    analysis = analyze_collect_file(list_file, exit_code=2)
    assert analysis["nodes"] == ["tests/test_a.py::test_one"]
    assert analysis["unproven"] == [
        {"path": "test_broken.py", "kind": "collection_error"}]
    assert analysis["exit_success"] is False
    assert analysis["collection_errors_seen"] == 1


def test_empty_and_non_text_input() -> None:
    analysis = analyze_collect_text("", exit_code=5)  # 未收集到任何测试
    assert analysis["nodes"] == []
    assert analysis["counts"]["unique_nodes"] == 0
    assert analysis["exit_success"] is False
    report = compare_to_expected(analysis, [])
    assert report["node_sets_equal"] is True
    assert report["completeness"] == "unknown"  # 空集+退出5 仍不可证完整
    with pytest.raises(ListAnalysisError):
        analyze_collect_text(b"bytes not text", exit_code=0)  # type: ignore[arg-type]
