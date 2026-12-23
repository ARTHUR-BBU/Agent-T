"""Database-backed immutable rule versions and effective-version pointers.

Initialization is an explicit administrator action. Publication is deliberately
not exposed until validated candidates and approvals share this transaction.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from typing import Any

from app.services.account_store import AccountStore
from app.services.rule_snapshot import RuleSnapshot, capture_rule_snapshot


@dataclass(frozen=True)
class CapturedRuleVersion:
    """One database read binds exact rule bytes to their version and generation."""

    snapshot: RuleSnapshot
    version_id: str
    generation: int
    sha256: str


class RuleVersionStore:
    def __init__(self, accounts: AccountStore) -> None:
        self.accounts = accounts
        with closing(accounts._connect()) as conn, conn:
            existing = conn.execute("PRAGMA table_info(rule_active_versions)").fetchall()
            if existing and "generation" not in {row["name"] for row in existing}:
                raise RuntimeError("旧版规则活动指针需要安全迁移；请使用新的试验库")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS rule_versions (
                    id TEXT PRIMARY KEY, category TEXT NOT NULL, sha256 TEXT NOT NULL,
                    content BLOB NOT NULL, actor_id TEXT NOT NULL REFERENCES account_users(id),
                    created_at REAL NOT NULL, UNIQUE(category, sha256)
                );
                CREATE TABLE IF NOT EXISTS rule_active_versions (
                    category TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES rule_versions(id),
                    generation INTEGER NOT NULL CHECK(generation >= 1)
                );
                CREATE TRIGGER IF NOT EXISTS active_version_no_replace BEFORE INSERT ON rule_active_versions
                WHEN EXISTS (SELECT 1 FROM rule_active_versions WHERE category=NEW.category)
                BEGIN SELECT RAISE(ABORT, 'active version cannot be replaced'); END;
                CREATE TRIGGER IF NOT EXISTS active_version_no_delete BEFORE DELETE ON rule_active_versions
                BEGIN SELECT RAISE(ABORT, 'active version cannot be deleted'); END;
                CREATE TRIGGER IF NOT EXISTS active_version_generation BEFORE UPDATE ON rule_active_versions
                WHEN NEW.category != OLD.category OR NEW.generation != OLD.generation + 1
                BEGIN SELECT RAISE(ABORT, 'active generation must advance'); END;
                CREATE TRIGGER IF NOT EXISTS rule_versions_no_update BEFORE UPDATE ON rule_versions
                BEGIN SELECT RAISE(ABORT, 'versions are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS rule_versions_no_delete BEFORE DELETE ON rule_versions
                BEGIN SELECT RAISE(ABORT, 'versions are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS rule_versions_no_replace BEFORE INSERT ON rule_versions
                WHEN EXISTS (SELECT 1 FROM rule_versions WHERE id=NEW.id OR
                             (category=NEW.category AND sha256=NEW.sha256))
                BEGIN SELECT RAISE(ABORT, 'versions are append-only'); END;
            """)

    def initialize(self, token: str, category: str, content: bytes) -> dict[str, Any]:
        self.accounts.authenticate(token, admin=True)
        if not isinstance(content, bytes) or not content or len(content) > 2_000_000:
            raise ValueError("规则内容无效或过大")
        digest = hashlib.sha256(content).hexdigest()
        RuleSnapshot(category=category, config_bytes=content, content_version=digest[:12])
        if content != capture_rule_snapshot(category).config_bytes:
            raise ValueError("初始规则必须与当前文件一致")
        with closing(self.accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = self.accounts._session(conn, token, admin=True)
            if conn.execute("SELECT 1 FROM rule_active_versions WHERE category=?", (category,)).fetchone():
                raise ValueError("品类规则版本已初始化")
            version_id, now = uuid.uuid4().hex, time.time()
            # 施工卡-20261114-2：INSERT 一律写明确列名，不再依赖列序
            conn.execute("INSERT INTO rule_versions (id,category,sha256,content,actor_id,created_at) "
                         "VALUES (?,?,?,?,?,?)", (
                version_id, category, digest, content, actor["id"], now,
            ))
            conn.execute("INSERT INTO rule_active_versions (category,version_id,generation) VALUES (?,?,1)",
                         (category, version_id))
            self.accounts._audit(conn, actor["id"], "initialize_rule_version", version_id)
            return {"id": version_id, "category": category, "sha256": digest,
                    "actor_id": actor["id"], "created_at": now}

    def upgrade_to_code(self, token: str, category: str,
                        expected_generation: int,
                        request_id: str = "") -> dict[str, Any]:
        """升级维护通路（gen2 专项，盲测整改 P2-2 收口）：把激活版本整体
        升级为当前代码侧规则文件（与 initialize 同源同护栏），gen N → N+1。

        背景：条目级候选构建器（rule_candidate_builder.build_candidate）
        只支持单词模式 existence 项，装不下 mc 结构（missing_clause/
        keywords/existence_fallback 等字段）——代码侧 yaml 已过 CI+双审计+
        法务签认，DB 需要一条受控通路与之对齐，否则生产 mc_section 永远
        落不了地。护栏（逐条 fail-closed）：
        - admin 会话必需（路由+本方法双重校验，与 initialize 同款）
        - 内容不收参数——只取 capture_rule_snapshot(category) 的仓库文件
          字节（源头唯一，禁止 API 传内容上来）
        - expected_generation 必须与当前激活代次一致（并发保护）
        - 审计行 upgrade_rule_version_to_code 留痕；旧版本内容原样保留
          在 rule_versions（rollback 通路可回）"""
        self.accounts.authenticate(token, admin=True)
        if not isinstance(expected_generation, int) or isinstance(expected_generation, bool) or expected_generation < 1:
            raise ValueError("规则基线代次无效")
        content = capture_rule_snapshot(category).config_bytes
        digest = hashlib.sha256(content).hexdigest()
        RuleSnapshot(category=category, config_bytes=content, content_version=digest[:12])
        # 发布事件表保障（codex P1 整改前置）：rule_release_events 由发布服务
        # 建表——升级路径可能先于任何一次 publish 执行，先 ensure 再进事务
        from app.services.rule_release import RuleReleaseService
        RuleReleaseService(self.accounts)
        with closing(self.accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = self.accounts._session(conn, token, admin=True)
            row = conn.execute(
                "SELECT a.generation AS generation, a.version_id AS version_id FROM rule_active_versions a "
                "JOIN rule_versions v ON v.id=a.version_id WHERE a.category=? AND v.category=?",
                (category, category)).fetchone()
            if row is None:
                raise ValueError("品类规则版本未初始化")
            if int(row["generation"]) != expected_generation:
                raise ValueError("规则基线代次已变化")
            previous_version_id = row["version_id"]
            now = time.time()
            # 同字节版本复用（codex P2 整改）：rule_versions 有 UNIQUE(category,
            # sha256)——仓库文件已在库（如从当前代码 initialize 过）时直接激活
            # 既有版本，无条件 INSERT 会撞唯一约束
            existing = conn.execute(
                "SELECT id FROM rule_versions WHERE category=? AND sha256=?",
                (category, digest)).fetchone()
            if existing is not None:
                version_id = existing["id"]
            else:
                version_id = uuid.uuid4().hex
                conn.execute("INSERT INTO rule_versions (id,category,sha256,content,actor_id,created_at) "
                             "VALUES (?,?,?,?,?,?)", (
                    version_id, category, digest, content, actor["id"], now,
                ))
            conn.execute("UPDATE rule_active_versions SET version_id=?, generation=? WHERE category=?",
                         (version_id, expected_generation + 1, category))
            # 发布事件留痕（codex P1 整改）：rollback 有效性闸查
            # rule_release_events（version_id 或 previous_version_id 命中）——
            # 升级不写事件=回退路断（「目标版本未曾生效」）。同事务写事件，
            # 新旧两版都可经 rollback 回达
            conn.execute("INSERT INTO rule_release_events "
                         "(id,category,action,previous_version_id,version_id,previous_generation,generation,"
                         "actor_id,request_id,fingerprint,candidate_id,validation_id,review_id,full_result_id,"
                         "reason,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                uuid.uuid4().hex, category, "upgrade", previous_version_id, version_id,
                expected_generation, expected_generation + 1, actor["id"],
                # 热修（测试线生产实跑 P1）：request_id 用调用方传入值——此前
                # 硬编码 f"upgrade-to-code-gen{N}"，而事件表 UNIQUE(actor_id,
                # request_id) → 同代第二次调用（另一品类）必撞唯一约束 503
                request_id or f"upgrade-to-code-{category}-gen{expected_generation + 1}", digest,
                "", "", "", "", "upgrade-to-code 维护通路：激活版本对齐当前代码侧规则文件", now,
            ))
            self.accounts._audit(conn, actor["id"], "upgrade_rule_version_to_code", version_id)
            return {"id": version_id, "category": category, "sha256": digest,
                    "generation": expected_generation + 1,
                    "actor_id": actor["id"], "created_at": now}

    def current(self, category: str) -> RuleSnapshot:
        return self.capture_current(category).snapshot

    def capture_current(self, category: str) -> CapturedRuleVersion:
        """Capture bytes and pointer metadata together; never reread the pointer to label them."""
        with closing(self.accounts._connect()) as conn:
            row = conn.execute(
                "SELECT v.*, a.generation AS active_generation FROM rule_active_versions a JOIN rule_versions v ON v.id=a.version_id "
                "WHERE a.category=? AND v.category=a.category", (category,),
            ).fetchone()
            if row is None:
                raise ValueError("品类规则版本未初始化")
            raw = row["content"]
            digest = hashlib.sha256(raw).hexdigest()
            if digest != row["sha256"]:
                raise ValueError("规则版本内容损坏")
            snapshot = RuleSnapshot(category=category, config_bytes=raw, content_version=digest[:12])
            return CapturedRuleVersion(snapshot=snapshot, version_id=row["id"],
                                       generation=row["active_generation"], sha256=digest)
