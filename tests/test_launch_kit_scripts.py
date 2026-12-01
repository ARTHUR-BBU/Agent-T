# -*- coding: utf-8 -*-
"""交付包脚本门禁（FB-19 / FB-22，2026-12-01）：scripts/launch-kit/ 下的
交付脚本源码进仓库，编码与内容纪律用测试钉死。

批处理纪律：bat 产物必须 GBK 可解码 + CRLF 完整；chcp 65001 段内只许
ASCII（65001 段只放 ssh 与退出码捕获，中文提示全在 chcp 936 段）。
门禁**只读验收已交付产物**（与 src-utf8 源逐字节对账），不代生成——
产物重建走 scripts/launch-kit/make_gbk.py。"""
from __future__ import annotations

import os
import subprocess

from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1] / "scripts" / "launch-kit"


def _expected_gbk_bytes(name: str) -> tuple[bytes, str]:
    """从 src-utf8 源推导预期 GBK+CRLF 字节（**只在内存推导，不写盘**——
    门禁只读验收已交付产物，交付文件缺失或被改坏必须红，不许测试自己
    重新生成把问题盖掉）。"""
    content = (BASE / "src-utf8" / name).read_text(encoding="utf-8")
    raw = content.replace("\r\n", "\n").replace("\n", "\r\n").encode("gbk")
    return raw, raw.decode("gbk")  # 可解码性在此自证


def test_bootstrap_bat_artifact_discipline_and_exit_code_branches():
    """FB-19：初始化管理员.bat 按 ssh 退出码分成败两路提示。
    ①产物**已交付且与源逐字节一致**（只读验收——缺文件/被改坏即红，
    测试不代为重生成）；
    ②产物纪律：GBK 可解码（逐字节对账已含 CRLF 完整性）/ chcp 65001
    段纯 ASCII；
    ③内容契约：必须在 chcp 936 前捕获 errorlevel（chcp 自身会清
    errorlevel——读晚了拿到的是 chcp 的 0，不是 ssh 的退出码）；
    成功/失败两路各有明确下一步指引，失败路含「已初始化过」歧义消解。"""
    artifact = BASE / "初始化管理员.bat"
    assert artifact.is_file(), (
        "交付产物缺失：请先跑 python -X utf8 scripts/launch-kit/make_gbk.py "
        "从 src-utf8 源生成（门禁只验收、不代生成）")
    expected_raw, expected_text = _expected_gbk_bytes("初始化管理员.bat")
    delivered = artifact.read_bytes()
    assert delivered == expected_raw, (
        "已交付 BAT 与 src-utf8 源推导的字节不一致（被改坏或源已改未重建）")
    text = expected_text
    lines = text.split("\r\n")
    in_ascii_section = False
    for line in lines:
        if line.startswith("chcp 65001"):
            in_ascii_section = True
            continue
        if line.startswith("chcp 936"):
            in_ascii_section = False
        if in_ascii_section and line and any(ord(c) > 127 for c in line):
            raise AssertionError(f"chcp 65001 段含非 ASCII：{line!r}")
    # 退出码必须在 chcp 936 之前捕获（chcp 会覆盖 errorlevel）
    ssh_idx = next(i for i, line in enumerate(lines) if "ssh.exe" in line)
    set_idx = next(i for i, line in enumerate(lines)
                   if line.startswith("set BOOTSTRAP_EXIT"))
    chcp_back_idx = next(i for i, line in enumerate(lines)
                         if line.startswith("chcp 936"))
    assert ssh_idx < set_idx < chcp_back_idx, "退出码必须在 chcp 936 之前捕获"
    # 成败两路各自成话，不共享一句含糊提示
    assert 'if "%BOOTSTRAP_EXIT%"=="0"' in text
    assert "【成功】" in text and "打开Agent-T.bat" in text
    assert "【未完成】" in text and "退出码" in text
    assert "账户系统已初始化" in text, "失败路必须消解「已初始化过」的歧义"


@pytest.mark.skipif(os.name != "nt", reason="批处理替身走读为 Windows 专项")
@pytest.mark.parametrize("exit_code,label", [
    (0, "【成功】"),
    (3, "【未完成】"),      # 业务失败：容器内脚本非零退出
    (255, "【未完成】"),    # 连接失败：ssh 自身错误码
])
def test_bootstrap_bat_exit_code_branches_with_local_ssh_stub(
        tmp_path, exit_code, label):
    """FB-19 三态走读（codex）：用本地 SSH 替身真实执行 bat（cmd 子进程
    跑临时副本），验证窗口提示与退出码对应：0 → 成功话术；3（业务失败）
    / 255（连接失败）→ 未完成话术并带退出码。替身=把 ssh 命令行替换为
    `exit /b <code>`（不连服务器）；pause 行剔除（无交互终端）。"""
    _, source = _expected_gbk_bytes("初始化管理员.bat")
    stubbed = []
    for line in source.split("\r\n"):
        if line.startswith("%SystemRoot%"):
            # ssh 替身：作为「外部命令」返回退出码（exit /b 会终止整个
            # 批处理、跑不到提示段——必须经 cmd /c 包装成子命令）
            stubbed.append(f"cmd /c exit /b {exit_code}")
        elif line == "pause":
            continue  # 无交互终端，pause 会挂死子进程
        elif line.startswith("chcp"):
            continue  # 切页语义不在本走读范围（管道子进程下解码不稳）；
            # 编码纪律由静态门禁钉死：65001 段纯 ASCII ⇒ 切页前后均安全
        else:
            stubbed.append(line)
    run_bat = tmp_path / "bootstrap-stub.bat"
    run_bat.write_bytes("\r\n".join(stubbed).encode("gbk"))
    proc = subprocess.run(
        ["cmd", "/c", str(run_bat)], cwd=str(tmp_path),
        capture_output=True, timeout=60, check=False,
        stdin=subprocess.DEVNULL)
    out = proc.stdout.decode("gbk", errors="replace")
    assert label in out, (
        f"退出码 {exit_code} 的窗口提示必须含 {label}；实测输出：\n{out[-600:]}")
    if exit_code == 0:
        assert "打开Agent-T.bat" in out, "成功路必须给下一步"
        assert "【未完成】" not in out
    else:
        assert str(exit_code) in out, "未完成路必须带真实退出码"
        assert "维护人员" in out, "失败路必须给求助去向"
        assert "【成功】" not in out


def test_usage_guide_explains_two_gates_with_one_credential_set():
    """FB-22（codex 复核轮口径）：使用说明按「屏幕上看到的是哪一屏」逐
    道门写。五组契约：
    ①外层门禁弹窗与站内登录页分别解释（两道独立界面）；
    ②「同一套凭据」必须交代为本次交付的配置前提（建管理员脚本只建
      站内账号，不自动改外层门禁）；
    ③「完全不回显」归位到初始化黑窗口（getpass），浏览器弹窗是圆点回显；
    ④不得出现「见 503 就重建管理员」的误导指引、不得写死品类数；
    ⑤保留 M2 隔离验收未完成的如实提醒。"""
    guide = (BASE / "使用说明.txt").read_text(encoding="utf-8")
    assert "第一道门" in guide and "第二道门" in guide, "必须逐道门分述"
    assert "同一套" in guide and "部署时单独配置" in guide, \
        "同一套是本次交付的配置前提，必须交代清楚（建管理员不改外层门禁）"
    assert "完全不回显" in guide, "黑窗口 getpass 完全不回显必须写明"
    assert "圆点" in guide, "浏览器弹窗的圆点回显要与黑窗口区分"
    assert "登录信息.txt" in guide, "凭据唯一出处（桌面登录信息.txt）必须指明"
    assert "预填" in guide, "浏览器预填错误账号的处理必须写明"
    assert "503" not in guide, "不得保留「见 503 就重建管理员」的误导指引"
    assert "四个品类" not in guide and "四类" not in guide, "不得写死品类数"
    assert "隔离" in guide and "验收" in guide, \
        "M2 隔离验收未完成的如实提醒必须保留"
