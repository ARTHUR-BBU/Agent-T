"""全局测试夹具。

预审默认关闭：现有全套测试（金标/回放/E2E）的上传路径不允许依赖真实 LLM
分类（CI 带真实 Key 时会把测试结果变成非确定性）。预审自己的测试用
monkeypatch.setenv("PRECHECK_ENABLED", "true") 显式打开。

限频默认关闭：全套测试共享进程内限频器单例，TestClient 的 IP 恒为
"testclient"，一次 pytest 的 upload 总数远超默认 10 次/分钟——不关必挂
全部 API 测试。限频自己的测试用 monkeypatch.setenv 显式设置限额，并在
teardown 清桶防止污染后续测试文件（阶段 0.5）。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# Collection imports application modules before fixtures run. Never let an
# ordinary test run open the application's default persistent review store.
# Explicit caller configuration remains supported for isolated subprocesses.
_test_store_dir = None
_store_path = os.environ.get("STORE_DB_PATH")
if not _store_path or _store_path == os.environ.get("_AGENT_T_PYTEST_GENERATED_STORE"):
    _test_store_dir = tempfile.TemporaryDirectory(prefix="agent-t-pytest-")
    os.environ["STORE_DB_PATH"] = str(Path(_test_store_dir.name) / "reviews.sqlite")
    os.environ["_AGENT_T_PYTEST_GENERATED_STORE"] = os.environ["STORE_DB_PATH"]


@pytest.fixture(autouse=True)
def _precheck_off(monkeypatch):
    monkeypatch.setenv("PRECHECK_ENABLED", "false")


@pytest.fixture(autouse=True)
def _quality_off(monkeypatch):
    """质量层默认关闭（生产默认开）：与 _precheck_off 同构——质量层自己的
    测试用 monkeypatch.setenv("QUALITY_ENABLED", "true") 显式打开，
    其余全套测试的上传路径不依赖 LLM 观察层（确定性红线）。"""
    monkeypatch.setenv("QUALITY_ENABLED", "false")


@pytest.fixture(autouse=True)
def _objections_off(monkeypatch):
    """异议层默认关闭（生产默认开）：同上四件套之一。"""
    monkeypatch.setenv("OBJECTIONS_ENABLED", "false")


@pytest.fixture(autouse=True)
def _rate_limit_off(monkeypatch):
    # 时序提醒（小智娘门禁 P3-5）：本 fixture 是 function 级，module/session 级
    # fixture 的 setup 发生在它之前，若未来有人在模块级 fixture 里打 API 且
    # 未显式设限频 env，会在默认限额下踩 429——届时请在那个 fixture 的 env
    # 里显式关闭（参照 test_frontend_e2e.py 的做法）
    monkeypatch.setenv("RATE_LIMIT_UPLOAD_PER_MINUTE", "0")
    monkeypatch.setenv("RATE_LIMIT_ASK_PER_MINUTE", "0")
    # 双保险（CI flake：run 34910117239 首跑 test_stance 撞 429，弱机时序、
    # 本地无法复现，重跑即绿）：setup 时清一次桶——无论此前谁污染了共享
    # 限频器单例，每个测试开始时桶都是空的；env=0 + 空桶双通道防 429。
    from app.services import rate_limit

    rate_limit.reset_for_tests()


@pytest.fixture(autouse=True)
def _rate_limit_reset():
    yield
    from app.services import rate_limit

    rate_limit.reset_for_tests()


# 新增 LLM 供应商时须同步扩本清单（对照 app/services/llm_ask.py 的 Key
# 读取面：_deepseek_key/_zhipu_key/_xai_key/EnvAskAuth，含双名回退链）
_AMBIENT_LLM_KEY_VARS = (
    "DEEPSEEK_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY",
    "XAI_API_KEY", "GROK_API_KEY",
)


@pytest.fixture(autouse=True)
def _ambient_llm_keys_off(monkeypatch):
    """宿主机密闭性（2026-12-19 实锤根因）：宿主环境新配的真实 LLM Key（如
    智谱 GLM 编码环境）会让全套测试的后台审查线程打**真实网络请求**——
    worker 挂死→并发审查槽位 15s 排不空→setup 成片假红（上轮全量 21 failed
    +119 errors 全部此根因；屏蔽 ZHIPU_API_KEY 后毒源文件 155s/10 错
    变 9.8s/全绿）。每个测试前一律清掉 LLM Key 变量；需要真 Key 的
    live 专项（PRECHECK_LIVE=1，见 CLAUDE.md eval 命令）显式豁免。"""
    if os.getenv("PRECHECK_LIVE") == "1":
        yield
        return
    for name in _AMBIENT_LLM_KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture(autouse=True)
def _review_slots_drained():
    """并发槽位隔离（CI 稳定性 P2）：每个测试开始前保证审查槽全部空闲。

    限频桶清理（上方 _rate_limit_off）只修频率 429；槽位 429（「审查排队
    已满」）是另一根因——upload 测试不等 done 返回后，后台 worker 仍占
    Semaphore(MAX_CONCURRENT_REVIEWS=4)，弱机 CI 上下一测上传即 429。
    """
    from tests.helpers import drain_review_slots

    drain_review_slots()
    yield
