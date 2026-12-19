"""Read-only local experiment for captured database rule versions.

Not a publication gate, production configuration, or contract access control.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from app.services.rule_snapshot import RuleSnapshot
from app.services.rule_versions import CapturedRuleVersion


class RuleBaselineUninitialized(ValueError):
    """可确认的基线未初始化（2A）：库里没有任何规则数据，且表形态是
    正常流程可达的（两表齐缺=从未初始化；两表皆空=已实例化存储未初始化）。

    继承 ValueError：precheck/worker/upload 等直调方的
    ``except ValueError`` 拒绝行为原样保留（codex 任务书约束 4）。"""


def read_trial_versions(path: Path) -> dict[str, CapturedRuleVersion]:
    if not path.is_absolute() or not path.is_file():
        raise ValueError("试验规则数据库不存在")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        # 2A：基线状态判定与实际读取在**同一只读事务**内（消除二次开连
        # 接的 TOCTOU——判定与读取之间库变化会把故障伪装成未初始化）。
        # 正常流程 initialize 在同一事务齐建两表，因此：
        #   两表齐缺 / 两表皆空  → 可确认未初始化（首次使用两种形态）；
        #   只存在其一（半套表，哪怕空表）或 versions 有行 → 一律**故障**
        #   （有历史版本=曾初始化过，丢指针/半套=需离线核查，绝不给
        #   初始化指引误导重建）
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        has_versions = "rule_versions" in tables
        has_active = "rule_active_versions" in tables
        if has_versions != has_active:
            raise ValueError("试验规则存储不完整（半套表），需离线核查")
        # 空表先用**实际读取语句**验证必要字段（codex 复核三：COUNT(*)
        # 不验证列结构——手工同名列不对的表会被误判成未初始化）；列缺失
        # 抛 OperationalError → 上层按加载故障处理（无初始化标识）
        if has_versions:
            conn.execute("SELECT id, category, sha256, content, actor_id, "
                         "created_at FROM rule_versions LIMIT 0")
        if has_active:
            conn.execute("SELECT category, version_id, generation "
                         "FROM rule_active_versions LIMIT 0")
        # 缺表或空表时核对初始化审计记录（codex 复核三）：initialize 路径
        # 必写 account_audit（rule_versions.py:85）——有审计记录而规则表
        # 缺失/清空 = 曾初始化过、数据丢失事故，绝非「从未初始化」
        def _has_initialization_audit() -> bool:
            if "account_audit" not in tables:
                return False
            return conn.execute(
                "SELECT 1 FROM account_audit "
                "WHERE action='initialize_rule_version' LIMIT 1"
            ).fetchone() is not None
        if not has_versions:
            if _has_initialization_audit():
                raise ValueError("规则数据丢失：存在初始化审计记录但规则表缺失，"
                                 "需离线核查")
            raise RuleBaselineUninitialized(
                "规则基线尚未初始化，请管理员在规则管理中初始化基线")
        versions_rows = conn.execute("SELECT COUNT(*) FROM rule_versions").fetchone()[0]
        active_rows = conn.execute("SELECT COUNT(*) FROM rule_active_versions").fetchone()[0]
        if versions_rows == 0 and active_rows == 0:
            if _has_initialization_audit():
                raise ValueError("规则数据丢失：存在初始化审计记录但规则表为空，"
                                 "需离线核查")
            raise RuleBaselineUninitialized(
                "规则基线尚未初始化，请管理员在规则管理中初始化基线")
        rows = conn.execute(
            "SELECT a.category,a.version_id,a.generation,v.category AS version_category,v.content,v.sha256 "
            "FROM rule_active_versions a LEFT JOIN rule_versions v ON v.id=a.version_id ORDER BY a.category"
        ).fetchall()
        if not rows or len(rows) > 128:
            raise ValueError("请先初始化试验规则基线")
        result = {}
        for row in rows:
            raw, category, version_id, generation = row["content"], row["category"], row["version_id"], row["generation"]
            if (not isinstance(category, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", category) or
                    row["version_category"] != category or not isinstance(version_id, str) or
                    not re.fullmatch(r"[0-9a-f]{32}", version_id) or type(generation) is not int or generation < 1 or
                    not isinstance(raw, bytes) or not raw or len(raw) > 2_000_000):
                raise ValueError("试验规则版本无效")
            digest = hashlib.sha256(raw).hexdigest()
            if digest != row["sha256"]:
                raise ValueError("试验规则版本摘要不匹配")
            snapshot = RuleSnapshot(category, raw, digest[:12])
            result[category] = CapturedRuleVersion(snapshot, version_id, generation, digest)
        return result
