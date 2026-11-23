# -*- coding: utf-8 -*-
"""M1 块 B 专项：依赖/环境文件级绑定——「考场环境封条」实拍与核验。

单元层（不触 HTTP）：
- 确定性：同环境连续两次 capture，digest 与明细逐字段一致；
- 明细完整性：distributions 含 pytest 自身（测试进程必装）、按 name
  排序；executable_sha256 与 sys.executable 文件实际哈希一致；digest
  可由明细离线复算（明细不含 digest 自身）。

正式链路（HTTP，复用链路文件夹具/辅助同源导入——同款隔离环境）：
- 全链跑通（已审批基线+迷你套件全绿）→ 任务开始/结束 evidence 均含
  environment_sha256 且开始=结束、响应 environment_drifted=False；
- 注入测试：开始实拍后把第二次 capture 替换为不同 digest（模拟结束
  拍照时环境清单变化）→ 证据失格（passed=0 + 原因入档「封条不一致」
  + evidence 里开始≠结束）——既有漂移语义，不新造废弃类别。

边界如实：封条=解释器可执行文件哈希+三方包清单快照，不含 OS 层与
文件系统外的环境差异（环境变量/DLL 等）；distributions 基于安装元
数据，不证明运行期实际加载版本；硬门禁 _TRUST_PREREQUISITES_UNMET
[0] 与 _FULL_REGRESSION_TRUST_READY 零改动（本轮只更新 [1] 措辞）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app  # noqa: E402
from app.services import regression_environment as renv  # noqa: E402
# 夹具/辅助与链路测试同源复用（同一隔离环境口径：迷你套件、金标替身、
# 探针冻结+具名审批）——避免多份夹具各自漂移。chain_env 仅作 pytest
# 夹具参数名使用（对 ruff 非代码引用）故挂 F401；签名参数与导入同名
# 按派活指示挂 F811（noqa 冗余无害——规则集无 RUF100）
from tests.test_m1_full_regression_publish_chain import (  # noqa: E402
    _freeze_and_approve,
    _h,
    _prepare_candidate,
    _probe_collected_nodeids,
    chain_env,  # noqa: F401 —— pytest 夹具同源导入（链路用例按参数名解析）
)

pytestmark = pytest.mark.skipif(os.name != "nt",
                                reason="链路用例依赖 Windows 专用执行器")

_ROOT = "/api/local-accounts/rules"


# ==================== 单元层：实拍确定性/完整性 ====================

def test_capture_is_deterministic_in_same_environment() -> None:
    first = renv.capture_environment_manifest()
    second = renv.capture_environment_manifest()
    assert first["environment_sha256"], "digest 必须存在且非空"
    assert first["environment_sha256"] == second["environment_sha256"], \
        "同环境两次实拍 digest 必须一致（确定性）"
    detail_keys = {"python_version", "python_executable", "executable_sha256",
                   "platform", "distributions"}
    assert detail_keys <= set(first), f"明细字段必须齐备：{sorted(first)}"
    assert {k: v for k, v in first.items() if k != "environment_sha256"} == \
        {k: v for k, v in second.items() if k != "environment_sha256"}, \
        "同环境两次实拍明细必须逐字段一致"
    # digest 只在返回顶层（明细不含自引用——可离线复算核对）
    payload = json.dumps({k: v for k, v in first.items()
                          if k != "environment_sha256"},
                         sort_keys=True, ensure_ascii=True,
                         separators=(",", ":"))
    assert hashlib.sha256(payload.encode("utf-8")).hexdigest() == \
        first["environment_sha256"], \
        "digest 必须等于明细规范化 JSON 的 SHA256（可复算）"


def test_capture_manifest_completeness() -> None:
    import sys

    manifest = renv.capture_environment_manifest()
    # executable_sha256 与 sys.executable 文件实际哈希一致（流式分块实现
    # 的独立对照：整读一次算）
    actual = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    assert manifest["executable_sha256"] == actual
    assert manifest["python_executable"] == str(sys.executable)
    assert manifest["platform"] == sys.platform
    assert manifest["python_version"]["major"] == sys.version_info.major
    assert manifest["python_version"]["minor"] == sys.version_info.minor
    # distributions 含 pytest 自身（测试进程必装）；按 name 排序；name 小写
    names = [entry[0] for entry in manifest["distributions"]]
    assert "pytest" in names, "三方包清单必须含 pytest（测试进程必装）"
    assert names == sorted(names), "distributions 必须按 name 排序（确定性口径）"
    assert all(name == name.lower() for name in names)
    versions = dict(manifest["distributions"])
    assert versions["pytest"], "pytest 版本必须非空"


# ==================== 正式生产者接线（HTTP 链路） ====================

def test_full_regression_evidence_binds_environment_seal(
        chain_env: SimpleNamespace) -> None:  # noqa: F811
    """全链跑通：开始/结束 evidence 均含环境指纹且相等——封条进证据链。"""
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers=_h(env.alice_token, env.alice_csrf))
        assert tested.status_code == 200 and tested.json()["passed"] is True
        collected = _probe_collected_nodeids(env, candidate)
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=collected)
        full = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                           json={"expected_generation": 1,
                                 "request_id": uuid.uuid4().hex,
                                 "timeout_seconds": 300}, headers=ah)
        assert full.status_code == 200, full.text[:400]
        body = full.json()
        assert body["passed"] is False and body["evidence_eligible"] is True, \
            "全绿环境无漂移：应停在硬门禁（passed=False）而非证据失格"
        assert body["environment_drifted"] is False, "同环境双拍必须一致"
        assert body["environment_sha256"], "响应必须带结束实拍指纹"
        with sqlite3.connect(env.account_db) as conn:
            job = conn.execute(
                "SELECT evidence_json, result_evidence_json "
                "FROM rule_regression_jobs ORDER BY started_at DESC "
                "LIMIT 1").fetchone()
        start_evidence = json.loads(job[0])
        result_evidence = json.loads(job[1])
        assert start_evidence["environment_sha256"] == body["environment_sha256"], \
            "开始实拍指纹必须与结束实拍一致（同环境）"
        assert result_evidence["environment_sha256_start"] == \
            result_evidence["environment_sha256_record"], \
            "结束证据里开始/结束指纹必须成对落库且相等"
        # 与测试进程同解释器同环境：服务端指纹 == 此处实拍（可复核）
        assert start_evidence["environment_sha256"] == \
            renv.capture_environment_manifest()["environment_sha256"]


def test_environment_drift_invalidates_evidence(
        chain_env: SimpleNamespace,  # noqa: F811 夹具参数名解析
        monkeypatch: pytest.MonkeyPatch) -> None:
    """注入测试：结束实拍被替换为不同 digest（模拟环境清单运行期变化）
    → 证据失格 passed=0 + 原因入档 + evidence 开始≠结束——不落正式凭据。"""
    env = chain_env
    real_capture = renv.capture_environment_manifest()
    # 注入序列：capture 第 1 次调用（开始侧）=真实实拍，第 2 次（结束
    # 侧）=漂移指纹——模拟「考场环境在运行期间被换」（依赖包增删/解释
    # 器替换都会改变 digest；服务端比对开始/结束 digest，语义对齐既有
    # 输入清单漂移）
    seq = iter((real_capture,))

    def _first_real_then_drifted():
        try:
            return next(seq)
        except StopIteration:
            return {**real_capture, "environment_sha256": "e" * 64}

    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers=_h(env.alice_token, env.alice_csrf))
        assert tested.status_code == 200 and tested.json()["passed"] is True
        collected = _probe_collected_nodeids(env, candidate)
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=collected)
        monkeypatch.setattr(renv, "capture_environment_manifest",
                            _first_real_then_drifted)
        drifted = client.post(
            f"{_ROOT}/candidates/{candidate['id']}/full-regression",
            json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                  "timeout_seconds": 300}, headers=ah)
        assert drifted.status_code == 200, drifted.text[:400]
        body = drifted.json()
        assert body["passed"] is False and body["evidence_eligible"] is False, \
            "环境封条不一致必须证据失格"
        assert any("封条" in reason and "漂移" in reason
                   for reason in body["not_passed_reasons"]), \
            f"漂移原因必须入档（封条口径）：{body['not_passed_reasons']}"
        assert body["environment_drifted"] is True
        with sqlite3.connect(env.account_db) as conn:
            row = conn.execute(
                "SELECT passed FROM rule_full_regression_results "
                "WHERE id=?", (body["full_result_id"],)).fetchone()
            job = conn.execute(
                "SELECT result_evidence_json FROM rule_regression_jobs "
                "ORDER BY started_at DESC LIMIT 1").fetchone()
        assert row == (0,), "漂移行必须如实 passed=0"
        result_evidence = json.loads(job[0])
        assert result_evidence["environment_sha256_start"] != \
            result_evidence["environment_sha256_record"], \
            "证据里开始≠结束指纹必须如实成对落库"
