"""测试共享工具。"""
from __future__ import annotations

import hashlib
import os
import time


def create_active_account(store, admin_token, username, display_name, password, role):
    """Create a test account and exercise mandatory first-login password change."""
    temporary = "temporary-test-password-123"
    user = store.create_user(admin_token, username, display_name, temporary, role)
    token = store.login(username, temporary)
    store.change_password(token, temporary, password)
    return user


def candidate_check() -> bool:
    """是否运行在候选规则回归沙箱内（执行器注入 AGENT_RULE_CANDIDATE_CHECK=1）。

    沙箱内活配置=被测候选本身：钉死条目集合/条数的断言按 test_nda_gold 先例
    只钉基线下界——候选新增条目不是主链路回归。
    """
    return os.getenv("AGENT_RULE_CANDIDATE_CHECK") == "1"


def fresh_add_draft(base_sha256: str, **overrides) -> dict:
    """与当前活配置不冲突的 procurement「新增检查项」草稿（测试候选防撞）。

    发布机制类测试（提交/校验/审核/发布/完整回归链路）验的是机制，不是某个
    具体编号；但草稿字段写死后，在候选回归沙箱内会与被测候选本身撞车
    （沙箱活配置已含「交付清单」→ 422 编号已存在/名称重复/关键词重复）。
    做法用真校验器 build_candidate 试错：撞了就给编号/名称/关键词同加序号
    后缀（正例随关键词同步替换），不绕过任何产品校验。
    """
    from app.services.rule_candidate_builder import build_candidate
    from app.services.rule_snapshot import capture_rule_snapshot

    base = {"category": "procurement", "operation": "add", "item_id": "delivery_checklist",
            "name": "交付清单", "description": "检查交付清单", "reason": "明确交付范围",
            "segment": "B", "literal": "交付清单", "positive": "依照交付清单验收",
            "negative": "仅安排验收"}
    base.update(overrides)
    snapshot = capture_rule_snapshot(base["category"])
    trial_sha = hashlib.sha256(snapshot.config_bytes).hexdigest()
    for n in range(1, 60):
        draft = dict(base)
        if n > 1:
            draft["item_id"] = f'{base["item_id"]}_{n}'
            draft["name"] = f'{base["name"]}{n}'
            draft["literal"] = f'{base["literal"]}{n}'
            draft["positive"] = base["positive"].replace(base["literal"], draft["literal"])
        try:
            build_candidate(snapshot, {**draft, "base_sha256": trial_sha})
        except ValueError:
            continue
        return {**draft, "base_sha256": base_sha256}
    raise AssertionError("60 次仍找不到不冲突的测试候选字段")


def wait_review_done(client, review_id: str, timeout: float = 30.0) -> dict:
    """审查已改后台任务：轮询直到 done/error（上传接口即时返回 review_id）。"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"/api/review/{review_id}")
        assert r.status_code == 200, f"查询失败 {r.status_code}"
        last = r.json()
        if last.get("status") not in ("processing", "pending"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"审查 {timeout}s 内未完成，最后状态 {last and last.get('status')}")


def upload_and_wait(
    client,
    path,
    category: str,
    timeout: float = 30.0,
    review_id: str | None = None,
) -> dict:
    """上传 fixtures 合同并等待审查完成，返回最终结果。

    review_id 传入时跳过上传（用于 category_confirm 后带最终品类重传的用例）。
    """
    from pathlib import Path

    if review_id is None:
        p = Path(path)
        r = client.post(
            "/api/upload",
            files={"file": (p.name, p.read_bytes(), "text/plain")},
            data={"category": category},
        )
        assert r.status_code == 200, f"上传失败 {r.status_code}: {r.text}"
        body = r.json()
        # 预审拦截守卫（小智娘回归风险清单 #1）：被 category_confirm 拦下时
        # 显式报「被预审拦截」，不能让 KeyError 爆得莫名其妙
        assert body.get("status") != "category_confirm", (
            "上传被预审拦截（category_confirm），"
            f"detected={body.get('precheck') and body['precheck'].get('detected_type')}，"
            f"suggested={body.get('suggested_category')}"
        )
        rid = body["review_id"]
    else:
        rid = review_id
    return wait_review_done(client, rid, timeout=timeout)


def drain_review_slots(timeout: float = 15.0) -> None:
    """等并发审查槽位全部空闲（CI 稳定性 P2 根治，审计定性强项非重跑关闭）。

    根因：_review_slots 是进程级 Semaphore(MAX_CONCURRENT_REVIEWS)，而多数
    上传测试不等 done 就返回——弱机 CI 上前序测试的后台 worker 还占着槽，
    下一个 upload 即 429「审查排队已满」。此前的限频桶清理只修了频率 429，
    槽位 429 是另一根因（run 35443962586 复发实证）。

    做法与 _rate_limit_reset 同构：autouse 夹具在每个测试 setup 时尝试一次
    性占满全部槽——占到即证明上一测试的 worker 已全部归还；占不到则短轮询
    等待，超时按「后台审查线程疑似泄漏」显式报错（宁可红得可诊断，不要随机
    429）。仅供测试基建使用，生产代码不得调用。
    """
    from app.api import routes

    total = routes.MAX_CONCURRENT_REVIEWS
    deadline = time.time() + timeout
    while True:
        acquired = 0
        while acquired < total and routes._review_slots.acquire(blocking=False):
            acquired += 1
        if acquired == total:
            routes._review_slots.release(total)
            return
        if acquired:
            routes._review_slots.release(acquired)
        if time.time() >= deadline:
            raise AssertionError(
                f"并发审查槽位 {timeout}s 未排空（{total} 个中仍有占用）——"
                "后台审查线程疑似泄漏或过慢，请排查而非调大超时"
            )
        time.sleep(0.05)
