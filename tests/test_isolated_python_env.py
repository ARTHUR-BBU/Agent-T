# -*- coding: utf-8 -*-
"""M1-D 专项：回归沙箱子进程环境「自给性」助手。

覆盖（对应 2026-11-24 真实全量 7151s 实测故障面）：
- 确定性口径：PYTHONNOUSERSITE=1 下 python_import_paths 仍包含用户
  site 目录（sysconfig 按 scheme 静态计算，不受该开关影响——期望值用
  测试进程正常环境下的 site.getusersitepackages() 独立对照）；
- 白名单负例：GLM_API_KEY / ACCOUNT_DB_PATH 等凭据与配置类变量绝不
  进入构造结果（绝不传密钥的契约钉死）；
- 金丝雀：导入清单含不存在模块 → RuntimeError 且消息含「不自给」；
  正例 ["yaml"] 在当前解释器通过；
- 真实孙进程视角：isolated_python_env 构造的环境**去掉 PYTHONPATH**
  后 `python -c "import yaml"` 必须成功——直接复现本次故障（孙进程
  自拼环境、靠 Python 自身 site 机制找包）。

用户 site 目录在本机必须真实存在（不存在则直接断言失败——写成本文
件里的硬断言而非 skip：skip 会让完整回归把它当拒绝项，掩盖环境失配）。
"""
from __future__ import annotations

import os
import site
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import isolated_python_env as env_module
from app.services.isolated_python_env import (
    _BASE_ALLOWLIST,
    assert_environment_self_contained,
    isolated_python_env,
    python_import_paths,
)


@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_user_site_path_survives_no_usersite(tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    expected_user_site = site.getusersitepackages()
    # 本机必须真实存在（见模块 docstring）——硬断言，不 skip
    assert expected_user_site and Path(expected_user_site).is_dir(), (
        "user site 目录不存在——非管理员 Windows 依赖安装落点缺失，"
        "部署环境需先行核查（该断言失败=环境失配，不是测试问题）")
    monkeypatch.setenv("PYTHONNOUSERSITE", "1")
    paths = python_import_paths(tmp_path)
    assert paths[0] == str(tmp_path), "root 必须固定首位"
    assert expected_user_site in paths, (
        f"PYTHONNOUSERSITE=1 下 user site 仍必须被静态计算出来：{paths}")
    # 确定性：连续两次调用结果一致
    assert paths == python_import_paths(tmp_path)


def test_allowlist_never_carries_secrets(tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GLM_API_KEY", "fake-secret-do-not-leak")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "should-not-propagate.sqlite"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "another-fake-secret")
    env = isolated_python_env(tmp_path, store_db_path=tmp_path / "store.sqlite",
                              temp_path=tmp_path)
    assert "GLM_API_KEY" not in env and "DEEPSEEK_API_KEY" not in env
    assert "ACCOUNT_DB_PATH" not in env, "配置类变量不得进入沙箱环境"
    # 白名单契约：结果键 ⊆ 白名单 ∪ 注入键集合
    injected = {"PYTHONPATH", "PYTHONUTF8", "PYTHONNOUSERSITE",
                "PYTHONPYCACHEPREFIX", "STORE_DB_PATH", "TEMP", "TMP"}
    assert set(env) <= set(_BASE_ALLOWLIST) | injected, \
        f"出现白名单之外的键：{sorted(set(env) - set(_BASE_ALLOWLIST) - injected)}"
    assert env["PYTHONNOUSERSITE"] == "1" and env["PYTHONUTF8"] == "1"
    assert env["STORE_DB_PATH"] == str(tmp_path / "store.sqlite")
    assert env["TEMP"] == str(tmp_path) and env["TMP"] == str(tmp_path)
    # extra 覆写生效且仍不含密钥
    env2 = isolated_python_env(tmp_path, store_db_path=tmp_path / "s.sqlite",
                               temp_path=tmp_path, extra={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"})
    assert env2["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"


def test_canary_detects_missing_module_and_passes_real_yaml(
        tmp_path: Path) -> None:
    env = isolated_python_env(tmp_path, store_db_path=tmp_path / "s.sqlite",
                              temp_path=tmp_path)
    # 正例：真实依赖在当前解释器可导入
    assert_environment_self_contained(env, ["yaml"])
    # 负例：清单含不存在模块 → RuntimeError 且消息含「不自给」与原因尾
    with pytest.raises(RuntimeError, match="不自给"):
        assert_environment_self_contained(env, ["yaml", "__no_such_module_m1d__"])
    with pytest.raises(RuntimeError, match="缺少的依赖须装进该解释器可发现的 site 目录"):
        assert_environment_self_contained(env, ["__no_such_module_m1d__"])


def test_grandchild_perspective_imports_yaml_without_pythonpath(
        tmp_path: Path) -> None:
    """直接复现 2026-11-24 故障面：孙进程自拼环境（无 PYTHONPATH、
    NOUSERSITE 也不再有注入路径兜底）只能靠解释器自身 site 机制——
    本机 PyYAML 在 user site，白名单缺 APPDATA 时这条必挂。"""
    env = isolated_python_env(tmp_path, store_db_path=tmp_path / "s.sqlite",
                              temp_path=tmp_path)
    probe = {key: value for key, value in env.items()
             if key not in ("PYTHONPATH", "PYTHONNOUSERSITE")}
    result = subprocess.run(
        [sys.executable, "-c", "import yaml, fastapi, uvicorn, pydantic, httpx; print('ok')"],
        env=probe, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=60, check=False)
    assert result.returncode == 0, (
        f"孙进程视角 import 失败（故障复现）：{result.stderr.decode('utf-8', 'replace')[-300:]}")
    assert result.stdout.strip() == b"ok"


def test_canary_imports_match_requirements_snapshot() -> None:
    """金丝雀清单与 requirements 文件对账（防止新依赖漏入金丝雀）：
    运行时依赖的顶层导入名逐一可映射（python-multipart 无稳定导入名，
    注释已豁免——此断言钉死其余包）。"""
    canary = set(env_module._CANARY_IMPORTS)
    expected = {"yaml", "fastapi", "uvicorn", "pydantic", "httpx",
                "pytest", "playwright", "docx", "langgraph", "langchain_core"}
    assert canary == expected
