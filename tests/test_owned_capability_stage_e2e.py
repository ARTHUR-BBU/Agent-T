"""codex 复核组3：用真实引擎形状验收工作台状态判定与阶段进度轨迹。

- llm_error 的真实形状：run_model_review 内部 LLM 调用失败 → scorecard
  unavailable(llm_error) + blind_skipped_reason 保持 None + 候选空（借
  chat_fn 注入连接错误，不配 key、不外发网络）；
- 无 key 全链轨迹：run_review 跑完整图（no_llm_key 降级），收集 on_stage/
  on_partial 序列——账户审查的阶段进度与共享模式同源（worker 把同一组
  回调落库），轨迹证明工作台进度行有真实数据可显示。
"""
from pathlib import Path


from app.services.account_store import AccountStore
from app.services.model_review import run_model_review
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "procurement_sample.txt"


def test_real_engine_llm_error_shape_is_failed_not_checked_empty():
    """真实 llm_error 形状喂给账户视图 → 补盲判 failed，绝不冒充「已检查无命中」。"""
    from app.api.routes_local_owned_reviews import _ai_view

    def boom(*args, **kwargs):
        raise ConnectionError("模拟供应商不可达（测试注入，无网络外发）")

    result = run_model_review(
        text="甲方应按约定支付货款。乙方应按期交付设备。",
        items=[{"id": "i1", "name": "付款条款", "status": "需关注", "quote": "甲方应按约定支付货款"}],
        category="procurement",
        chat_fn=boom,
    )
    # 引擎真实形状（model_review 内部 except 分支）
    assert result["scorecard"]["available"] is False
    assert result["scorecard"]["reason"] == "llm_error"
    assert result["blind_skipped_reason"] is None
    assert result["blind_candidates"] == []
    assert result["blind_enabled"] is True
    # 喂给账户视图：补盲必须 failed（借 scorecard 失败原因），统一清单如实报未完成
    data = {"scorecard": result["scorecard"], "blind_enabled": result["blind_enabled"],
            "blind_skipped_reason": result["blind_skipped_reason"],
            "blind_candidates": result["blind_candidates"],
            "quality": {"available": False, "reason": "llm_error", "observations": []}}
    view = _ai_view(data, {})
    assert view["blind"]["state"] == "failed" and view["blind"]["reason"] == "llm_error"
    assert view["quality"]["state"] == "failed"


def test_full_pipeline_no_key_trajectory_and_real_shapes(monkeypatch):
    """无 key 全链：轨迹（stage/completion 序列）与各模块真实形状，
    视图判定全 not_run——「未配置模型」绝不显示成「已检查无发现」。"""
    from app.graph.pipeline import reset_graph, run_review
    from app.api.routes_local_owned_reviews import _ai_view

    for key in ("DEEPSEEK_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY", "XAI_API_KEY", "GROK_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    stages: list[str] = []
    completions: list[str] = []
    reset_graph()
    result = run_review(
        "procurement_sample.txt", FIXTURE.read_bytes(), category="procurement",
        on_stage=stages.append,
        on_partial=lambda completion, fields: completions.append(completion),
    )
    # 阶段轨迹：扫描→评分必经；部分结果：规则完成→AI 部分→全部完成有序（真实序列）
    assert "scanning" in stages and "scoring" in stages
    assert completions == ["rules_complete", "ai_partial", "quality_complete", "fully_complete"]
    # 真实形状（无 key）：评分/质量/核验/异议全部 unavailable(no_llm_key)，补盲 skip=no_llm_key
    assert result["scorecard"]["reason"] == "no_llm_key"
    assert result["quality"]["reason"] in ("no_llm_key", "disabled")  # 本环境质量层开关关闭
    assert result["blind_skipped_reason"] == "no_llm_key"
    view = _ai_view(result, {})
    for module in ("blind", "quality", "objections"):
        assert view[module]["state"] == "not_run", f"{module} 在无 key 时必须如实判未运行"
    # 核验是确定性节点（不依赖模型）：无 key 也可能真跑出待确认问题——
    # 视图必须按真实产物判态，这里如实钉住引擎实际行为
    verify_state = view["verify"]["state"]
    assert verify_state in ("found", "empty", "not_run")
    if verify_state == "found":
        assert view["verify"]["questions"], "found 必须真的带问题列表"
    # 统一发现清单：无 key 下派生结果不得声称「已检查无发现」的底座数据
    assert view["findings"] is not None


def test_apply_partial_update_whitelist_and_missing_row(tmp_path):
    """worker 阶段落盘：白名单外字段丢弃、None 不写、行缺失静默跳过。"""
    from app.services.owned_review_worker import _apply_partial_update

    path = tmp_path / "partial.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    token = accounts.login("admin", "testing-password-123")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    rid = owned.create(token, filename="进度", status="processing")

    _apply_partial_update(accounts, rid, {"stage": "scanning", "evil_field": "x"})
    data = owned.get(token, rid)
    assert data["stage"] == "scanning" and "evil_field" not in data

    _apply_partial_update(accounts, rid, {"completion": "ai_partial", "scorecard": {"available": False},
                                          "items": None, "text": None})
    data = owned.get(token, rid)
    assert data["completion"] == "ai_partial"
    assert data["scorecard"] == {"available": False}
    assert "text" not in data  # None 值不写（processing 期间不下发正文）

    _apply_partial_update(accounts, "missing-row", {"stage": "scanning"})  # 行缺失静默跳过
