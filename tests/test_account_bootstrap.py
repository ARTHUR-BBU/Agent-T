"""The first administrator can only be provisioned through the local CLI."""
from app.services import account_bootstrap
from app.services.account_store import AccountStore


def test_bootstrap_runtime_error_prints_guidance_not_traceback(tmp_path, monkeypatch, capsys):
    """FB-21：AccountStore 构造期的 RuntimeError（结构不符/配置不一致/
    需迁移等 fail-closed）此前未捕获、以 traceback 直甩控制台用户——
    统一转「初始化未完成，请将下面的原因转给维护人员」+ 原始原因，
    退出码 1，绝不打印 Traceback。"""
    db = tmp_path / "broken.sqlite"
    monkeypatch.setattr(account_bootstrap.getpass, "getpass",
                        lambda _: "test-secret-password-123")

    def broken_init(self, _path):
        raise RuntimeError("账户数据库与启动配置不一致")

    monkeypatch.setattr(account_bootstrap.AccountStore, "__init__", broken_init)
    assert account_bootstrap.main(
        ["--db", str(db), "--username", "a", "--name", "A"]) == 1
    err = capsys.readouterr().err
    assert "初始化未完成" in err and "转给维护人员" in err, "统一人话开头"
    assert "账户数据库与启动配置不一致" in err, "原始原因必须保留"
    assert "Traceback" not in err


def test_bootstrap_real_legacy_database_reports_migration_reason(
        tmp_path, monkeypatch, capsys):
    """FB-21 复核项（codex）：不经 monkeypatch，用**真实旧结构库**触发
    AccountStore 构造期 RuntimeError（旧版 account_users 缺
    must_change_password 列且有行 → account_store.py:120 fail-closed），
    验证用户实际收到的提示。"""
    import sqlite3

    db = tmp_path / "legacy.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE account_users (id TEXT PRIMARY KEY, "
            "username TEXT NOT NULL UNIQUE, display_name TEXT, "
            "password_hash TEXT, role TEXT, active INTEGER, created_at REAL)")
        conn.execute("INSERT INTO account_users VALUES "
                     "('x','old','旧管理员','hash','admin',1,1.0)")
    monkeypatch.setattr(account_bootstrap.getpass, "getpass",
                        lambda _: "test-secret-password-123")
    assert account_bootstrap.main(
        ["--db", str(db), "--username", "a", "--name", "A"]) == 1
    err = capsys.readouterr().err
    assert "初始化未完成" in err and "转给维护人员" in err
    assert "安全迁移" in err, "真实原因（需安全迁移）必须原样透出"
    assert "Traceback" not in err


def test_bootstrap_cli_creates_once_without_printing_password(tmp_path, monkeypatch, capsys):
    db = tmp_path / "accounts.sqlite"
    password = "test-secret-password-123"
    monkeypatch.setattr(account_bootstrap.getpass, "getpass", lambda _: password)
    args = ["--db", str(db), "--username", "admin", "--name", "管理员"]
    assert account_bootstrap.main(args) == 0
    assert password not in capsys.readouterr().out
    token = AccountStore(db).login("admin", password)
    assert AccountStore(db).authenticate(token)["role"] == "admin"
    assert account_bootstrap.main(args) == 1


def test_bootstrap_rejects_review_database_before_password_prompt(tmp_path, monkeypatch):
    db = tmp_path / "reviews.sqlite"
    monkeypatch.setenv("STORE_DB_PATH", str(db))
    monkeypatch.setattr(account_bootstrap.getpass, "getpass", lambda _: (_ for _ in ()).throw(AssertionError()))
    assert account_bootstrap.main(["--db", str(db), "--username", "a", "--name", "A"]) == 2
    assert not db.exists()
