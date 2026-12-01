"""施工卡B：恢复代次链接线——金标开始/完成绑定校验、审核与发布盖章核验。

诚实边界：完整回归尚无真实生产写入路径，恢复后发布被完整回归盖章
事实性卡住（本套件断言这一事实，不伪造合格）；离线解锁工具（施工卡C）
未实现，测试以直插 action='unlock' 行模拟解锁事务（生产中该写入由 C
的受控维护窗口事务完成）。全部使用合成数据与独立临时数据库。
"""
from __future__ import annotations

import hashlib
import sqlite3
import time
import uuid

import pytest

from app.services.account_store import AccountStore
from app.services.rule_candidate_validation import GoldCheckResult
from app.services import rule_release, rule_review_ledger, rule_validation_service
from app.services.rule_release import RuleReleaseService
from app.services.rule_review_ledger import RuleReviewLedger
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_submission import RuleSubmissionService
from app.services.rule_validation_service import RuleValidationService
from app.services.rule_versions import RuleVersionStore

_PASSWORD = "testing-password-123"


def _fake_runner(candidate_snapshot):
    return GoldCheckResult(category=candidate_snapshot.category,
                           candidate_sha256=hashlib.sha256(candidate_snapshot.config_bytes).hexdigest(),
                           input_manifest_sha256="a" * 64, suite="tests/gold.py", passed=True,
                           passed_tests=3, collected_tests=3, skipped_tests=0, failed_test_ids=(),
                           exit_code=0, output_sha256="b" * 64)


@pytest.fixture
def generation_env(tmp_path, monkeypatch):
    """代次 0 的完整可用流：管理员+候选+金标（合成 runner）+审核。"""
    monkeypatch.setattr(rule_review_ledger, "current_input_manifest", lambda snapshot: "a" * 64)
    monkeypatch.setattr(rule_release, "current_input_manifest", lambda snapshot: "a" * 64)
    monkeypatch.setattr(rule_release, "current_full_manifest", lambda: "c" * 64)
    monkeypatch.setattr(rule_validation_service, "run_gold_checks", _fake_runner)
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    admin_token = accounts.login("admin", _PASSWORD)
    # codex 独立测试发现：夹具缺 rule_validation_recovery_log /
    # rule_full_regression_results——上游构造器先建全账本域与完整回归表
    RuleValidationService(accounts)
    RuleReleaseService(accounts)
    snapshot = capture_rule_snapshot("procurement")
    RuleVersionStore(accounts).initialize(admin_token, "procurement", snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add", "item_id": "custom_delivery",
             "name": "样例交付条款", "description": "检查样例交付条款", "reason": "明确交付范围",
             "segment": "B", "literal": "样例交付条款", "positive": "依照样例交付条款验收",
             "negative": "仅安排验收",
             "base_sha256": hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(admin_token, draft, expected_generation=1,
                                                       request_id=uuid.uuid4().hex)
    return {"accounts": accounts, "admin_token": admin_token, "candidate": candidate}


def _review(gen_env, validation):
    return RuleReviewLedger(gen_env["accounts"], versioned=True).review(
        gen_env["admin_token"], gen_env["candidate"]["id"], gen_env["candidate"]["sha256"],
        "approve", "审核通过", expected_validation_id=validation["id"])


def _insert_synthetic_full_result(gen_env):
    """测试专用夹具：完整回归无真实生产者（codex 施工卡3），此处仅合成。"""
    accounts, candidate = gen_env["accounts"], gen_env["candidate"]
    result_id = uuid.uuid4().hex
    with accounts._connect() as conn:
        conn.execute("INSERT INTO rule_full_regression_results "
                     "(id,candidate_id,candidate_sha256,base_generation,input_manifest_sha256,"
                     "passed,scope,created_at) VALUES (?,?,?,?,?,?,?,?)",
                     (result_id, candidate["id"], candidate["sha256"], candidate["base_generation"],
                      "c" * 64, 1, "complete_candidate_regression", time.time()))
    return result_id


def _simulate_unlock(accounts):
    """模拟施工卡C的离线解锁事务（直插解锁行；生产中由受控维护窗口完成）。"""
    token = accounts.login("admin", _PASSWORD)
    actor_id = accounts.authenticate(token)["id"]
    with accounts._connect() as conn, conn:
        conn.execute("INSERT INTO rule_validation_recovery_log "
                     "(id,action,actor_id,incident_reason,last_job_id,evidence_json,"
                     "db_file_identity,created_at) VALUES (?,?,?,?,?,?,?,?)",
                     (uuid.uuid4().hex, "unlock", actor_id, "expired_job", uuid.uuid4().hex,
                      '{"simulated": true}', "vol-test:file-test", time.time()))


def test_generation_zero_allows_unstamped_legacy_evidence(generation_env):
    """代次 0（从未恢复）：未盖章存量证据可直接发布（历史库语义）。"""
    accounts = generation_env["accounts"]
    validation = RuleValidationService(accounts).validate(generation_env["admin_token"],
                                                          generation_env["candidate"]["id"])
    review = _review(generation_env, validation)
    full = _insert_synthetic_full_result(generation_env)
    with accounts._connect() as conn:
        assert RuleValidationService(accounts).evidence_stamp(
            conn, validation["id"], "validation") is None  # 代次0无章
    service = RuleReleaseService(accounts)
    published = service.publish(generation_env["admin_token"], generation_env["candidate"]["id"],
                                expected_generation=1, validation_id=validation["id"],
                                review_id=review["id"], full_result_id=full,
                                request_id=uuid.uuid4().hex)
    assert published["generation"] == 2


def test_recovery_rejects_pre_recovery_evidence(generation_env):
    """恢复后：恢复前的金标/审核/完整回归即使内容合格也不能发布。"""
    accounts = generation_env["accounts"]
    validation = RuleValidationService(accounts).validate(generation_env["admin_token"],
                                                          generation_env["candidate"]["id"])
    review = _review(generation_env, validation)
    full = _insert_synthetic_full_result(generation_env)
    _simulate_unlock(accounts)
    with pytest.raises(ValueError, match="证据未盖章或代次不符"):
        RuleReleaseService(accounts).publish(
            generation_env["admin_token"], generation_env["candidate"]["id"],
            expected_generation=1, validation_id=validation["id"], review_id=review["id"],
            full_result_id=full, request_id=uuid.uuid4().hex)


def test_post_recovery_evidence_stamped_and_publish_still_blocked_by_full_regression(generation_env):
    """恢复后重新测试+审核 → 盖章=当前代次；发布卡在完整回归盖章（无生产者，如实）。"""
    accounts = generation_env["accounts"]
    _simulate_unlock(accounts)
    service = RuleValidationService(accounts)
    validation = service.validate(generation_env["admin_token"], generation_env["candidate"]["id"])
    with accounts._connect() as conn:
        assert service.evidence_stamp(conn, validation["id"], "validation") == 1
    review = _review(generation_env, validation)
    with accounts._connect() as conn:
        assert service.evidence_stamp(conn, review["id"], "review") == 1
    full = _insert_synthetic_full_result(generation_env)  # 合成完整回归：无盖章
    with pytest.raises(ValueError, match="证据未盖章或代次不符"):
        RuleReleaseService(accounts).publish(
            generation_env["admin_token"], generation_env["candidate"]["id"],
            expected_generation=1, validation_id=validation["id"], review_id=review["id"],
            full_result_id=full, request_id=uuid.uuid4().hex)


def test_second_recovery_invalidates_previous_recovery_evidence(generation_env):
    """恢复后新证据（代次1）在再次恢复（代次2）后同样作废。"""
    accounts = generation_env["accounts"]
    _simulate_unlock(accounts)
    service = RuleValidationService(accounts)
    validation = service.validate(generation_env["admin_token"], generation_env["candidate"]["id"])
    with accounts._connect() as conn:
        assert service.evidence_stamp(conn, validation["id"], "validation") == 1
    _simulate_unlock(accounts)  # 第二次恢复 → 代次2
    # 代次1 的旧金标不能配新审核：审核事务内核验金标章=当前代次
    with pytest.raises(ValueError, match="金标证据未盖章或代次不符"):
        _review(generation_env, validation)
    # 恢复后重新测试 → 新章代次2，审核放行并盖代次2
    validation2 = service.validate(generation_env["admin_token"], generation_env["candidate"]["id"])
    review = _review(generation_env, validation2)
    with accounts._connect() as conn:
        assert service.evidence_stamp(conn, review["id"], "review") == 2
        assert service.evidence_stamp(conn, validation2["id"], "validation") == 2


def test_generation_change_during_validation_discards_result(generation_env, monkeypatch):
    """运行期间代次变化：完成事务拒绝、任务 failed、不落结果不盖章。"""
    accounts = generation_env["accounts"]
    candidate = generation_env["candidate"]

    def runner_and_recovery(snapshot):
        _simulate_unlock(accounts)  # 模拟运行中途的离线恢复
        return _fake_runner(snapshot)

    monkeypatch.setattr(rule_validation_service, "run_gold_checks", runner_and_recovery)
    with pytest.raises(ValueError, match="安全恢复"):
        RuleValidationService(accounts).validate(generation_env["admin_token"], candidate["id"])
    with sqlite3.connect(accounts.path) as conn:
        job = conn.execute("SELECT status FROM rule_validation_jobs WHERE candidate_id=? "
                           "ORDER BY rowid DESC LIMIT 1", (candidate["id"],)).fetchone()
        assert job is not None and job[0] == "failed"
        assert conn.execute("SELECT COUNT(*) FROM rule_validation_results").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM rule_evidence_generations").fetchone()[0] == 0


def test_wrong_kind_stamp_does_not_satisfy_publish(generation_env, monkeypatch):
    """错类型盖章不能满足发布核验：构造审核行带 (id,'validation') 章——
    evidence_id 是主键，正确章无法与错类型章共存，故让写入方一开始就盖错，
    验证发布核验按 (id, kind) 对匹配、不认错类型章。"""
    accounts = generation_env["accounts"]
    _simulate_unlock(accounts)
    service = RuleValidationService(accounts)
    validation = service.validate(generation_env["admin_token"], generation_env["candidate"]["id"])
    # 模拟错类型写入方：审核盖章时盖成 'validation' 类型
    original_stamp = RuleValidationService.stamp_evidence

    def wrong_kind_stamp(self, conn, evidence_id, evidence_kind):
        return original_stamp(self, conn, evidence_id,
                              "validation" if evidence_kind == "review" else evidence_kind)

    monkeypatch.setattr(RuleValidationService, "stamp_evidence", wrong_kind_stamp)
    review = _review(generation_env, validation)  # 审核行+错类型章一并落库
    with accounts._connect() as conn:
        assert service.evidence_stamp(conn, review["id"], "review") is None  # 正确类型无章
        assert service.evidence_stamp(conn, review["id"], "validation") == 1  # 错类型章在
    full = _insert_synthetic_full_result(generation_env)
    with pytest.raises(ValueError, match="证据未盖章或代次不符"):
        RuleReleaseService(accounts).publish(
            generation_env["admin_token"], generation_env["candidate"]["id"],
            expected_generation=1, validation_id=validation["id"], review_id=review["id"],
            full_result_id=full, request_id=uuid.uuid4().hex)


def test_review_rollback_leaves_no_review_nor_stamp(generation_env, monkeypatch):
    """盖章与审核行同一事务：盖章失败 → 整体回滚，审核行也不存在。"""
    accounts = generation_env["accounts"]
    _simulate_unlock(accounts)  # 先恢复 → 代次1，金标带章，审核核验可通过
    validation = RuleValidationService(accounts).validate(generation_env["admin_token"],
                                                          generation_env["candidate"]["id"])
    # 审核写入路径在事务外先构造校验服务；这里让审核事务内的盖章抛错
    original_stamp = RuleValidationService.stamp_evidence

    def failing_stamp(self, conn, evidence_id, evidence_kind):
        if evidence_kind == "review":
            raise RuntimeError("盖章注入失败")
        return original_stamp(self, conn, evidence_id, evidence_kind)

    monkeypatch.setattr(RuleValidationService, "stamp_evidence", failing_stamp)
    with pytest.raises(RuntimeError, match="盖章注入失败"):
        _review(generation_env, validation)
    with sqlite3.connect(accounts.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM rule_candidate_reviews").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM rule_evidence_generations").fetchone()[0] == 1  # 仅金标章


def test_get_shows_expired_after_recovery(generation_env, monkeypatch):
    """恢复后详情不得把旧金标/旧审核展示为已通过（历史行本身保留可查）。"""
    monkeypatch.setattr(rule_review_ledger, "current_input_manifest", lambda snapshot: "a" * 64)
    from app.services.rule_review_ledger import RuleReviewLedger as Ledger

    accounts = generation_env["accounts"]
    validation = RuleValidationService(accounts).validate(generation_env["admin_token"],
                                                          generation_env["candidate"]["id"])
    _review(generation_env, validation)
    ledger = Ledger(accounts, versioned=True)
    # codex 复测：恢复前已 approve 审核 → 应为「已审核」而非「待审核」
    assert ledger.get(generation_env["admin_token"], generation_env["candidate"]["id"])["status"] == "已审核"
    _simulate_unlock(accounts)
    detail = ledger.get(generation_env["admin_token"], generation_env["candidate"]["id"])
    assert detail["status"] == "测试已过期（安全恢复后须重新测试并重新审核）"
    assert detail["review"] is not None  # 历史审核行保留可查


def test_get_second_read_detects_recovery_during_external_computation(generation_env, monkeypatch):
    """异步外部计算（current_input_manifest）期间发生恢复 → 二次读取判「状态已变化」。"""
    from app.services.rule_review_ledger import RuleReviewLedger as Ledger

    accounts = generation_env["accounts"]
    validation = RuleValidationService(accounts).validate(generation_env["admin_token"],
                                                          generation_env["candidate"]["id"])
    _review(generation_env, validation)
    ledger = Ledger(accounts, versioned=True)
    real_manifest = rule_review_ledger.current_input_manifest

    def manifest_and_recovery(snapshot):
        _simulate_unlock(accounts)  # 外部计算期间发生离线恢复
        return real_manifest(snapshot)

    monkeypatch.setattr(rule_review_ledger, "current_input_manifest", manifest_and_recovery)
    detail = ledger.get(generation_env["admin_token"], generation_env["candidate"]["id"])
    assert detail["status"] == "状态已变化，请刷新"


def test_reject_path_unaffected_by_generation(generation_env):
    """退回路径不因恢复代次/盖章而额外失效：恢复后 reject 照常可用（不盖章）。"""
    accounts = generation_env["accounts"]
    _simulate_unlock(accounts)
    RuleValidationService(accounts).validate(generation_env["admin_token"],
                                             generation_env["candidate"]["id"])
    decision = RuleReviewLedger(accounts, versioned=True).review(
        generation_env["admin_token"], generation_env["candidate"]["id"],
        generation_env["candidate"]["sha256"], "reject", "退回重写")
    assert decision["decision"] == "reject"
    with sqlite3.connect(accounts.path) as conn:
        assert conn.execute("SELECT decision FROM rule_candidate_reviews").fetchone()[0] == "reject"
        # reject 不盖章（codex 二轮：退回不依赖代次章）
        assert conn.execute("SELECT COUNT(*) FROM rule_evidence_generations").fetchone()[0] == 1  # 仅金标章


def test_reject_works_under_blocked_gate(generation_env):
    """正常风险闸（blocked=1）下退回照常可用（风险闸只拦 approve/新测试/发布）。"""
    accounts = generation_env["accounts"]
    with accounts._connect() as conn, conn:
        # 在线落闸（0→1 不受 no_online_reset 触发器限制）
        conn.execute("UPDATE rule_validation_control SET blocked=1, reason='test_block', "
                     "updated_at=? WHERE id=1", (time.time(),))
    decision = RuleReviewLedger(accounts, versioned=True).review(
        generation_env["admin_token"], generation_env["candidate"]["id"],
        generation_env["candidate"]["sha256"], "reject", "退回重写")
    assert decision["decision"] == "reject"


def test_reject_works_when_stamp_fails(generation_env, monkeypatch):
    """盖章机制故障不得连带退回失效：reject 路径不盖章，注入失败仍成功。"""
    accounts = generation_env["accounts"]
    _simulate_unlock(accounts)

    def failing_stamp(self, conn, evidence_id, evidence_kind):
        raise RuntimeError("盖章注入失败")

    monkeypatch.setattr(RuleValidationService, "stamp_evidence", failing_stamp)
    decision = RuleReviewLedger(accounts, versioned=True).review(
        generation_env["admin_token"], generation_env["candidate"]["id"],
        generation_env["candidate"]["sha256"], "reject", "退回重写")
    assert decision["decision"] == "reject"
    with sqlite3.connect(accounts.path) as conn:
        assert conn.execute("SELECT decision FROM rule_candidate_reviews").fetchone()[0] == "reject"


def test_reject_works_with_damaged_recovery_ledger(generation_env):
    """codex 三轮：账本域损坏（缺表）时 reject 不被构造器阻断——
    reject 不构造验证服务、不碰账本。"""
    accounts = generation_env["accounts"]
    RuleValidationService(accounts)  # 先建全账本域
    with sqlite3.connect(accounts.path) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        for name in ("evidence_generation_no_update", "evidence_generation_no_delete",
                     "evidence_generation_no_replace"):
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        conn.execute("DROP TABLE rule_evidence_generations")  # 账本损坏
    decision = RuleReviewLedger(accounts, versioned=True).review(
        generation_env["admin_token"], generation_env["candidate"]["id"],
        generation_env["candidate"]["sha256"], "reject", "退回重写")
    assert decision["decision"] == "reject"
