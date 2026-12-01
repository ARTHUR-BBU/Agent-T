"""FB-10：账户外壳出页口径的单元钉（不起子进程）。

页面停用旧上传入口的标记必须与 AccountModeBoundaryMiddleware 同一判定
（store_module._ACCOUNT_MODE），且由服务端出页时打好——首屏生效，不依赖
任何前端探测。本文件钉死 / 与 /account-management 的三个分支和 fail-closed。
全程合成数据；不调用真实模型/外部网络。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

import app.main as main_module
from app.main import app
from app.services import owned_review_maintenance
from app.services import store as store_module

_BASE = "http://127.0.0.1:8000"
_CLIENT = ("127.0.0.1", 12345)  # 账户模式的本机回环检查


def _client(**kwargs) -> TestClient:
    return TestClient(app, base_url=_BASE, client=_CLIENT, **kwargs)


def test_non_account_mode_serves_plain_shell(monkeypatch):
    """a) 非账户模式：两个路径都 200，出原始 index.html（裸 <body>，无标记）。"""
    monkeypatch.setattr(store_module, "_ACCOUNT_MODE", "0")
    monkeypatch.setattr(owned_review_maintenance, "enabled", lambda: False)
    with _client() as client:
        for path in ("/account-management", "/"):
            res = client.get(path)
            assert res.status_code == 200
            assert "<body>" in res.text
            assert '<body class="account-mode">' not in res.text


def test_account_boundary_without_workspace_marks_both_pages(monkeypatch):
    """b) 账户边界生效但工作台未全开：两个路径都 200，标记恰出现一次、
    不含裸 <body>，且含提示卡 account-mode-notice。"""
    monkeypatch.setattr(store_module, "_ACCOUNT_MODE", "1")
    monkeypatch.setattr(owned_review_maintenance, "enabled", lambda: False)
    with _client() as client:
        for path in ("/account-management", "/"):
            res = client.get(path)
            assert res.status_code == 200
            assert res.text.count('<body class="account-mode">') == 1
            assert "<body>" not in res.text
            assert "account-mode-notice" in res.text


def test_account_management_shell_has_hub_without_deprecated_notice(monkeypatch):
    """R6：账户模式管理页的提示卡改为入口中枢——含三个中枢节点与引导语，
    且不再出现「试用」字样的标题与「旧上传入口已停用」的旧说明。"""
    monkeypatch.setattr(store_module, "_ACCOUNT_MODE", "1")
    monkeypatch.setattr(owned_review_maintenance, "enabled", lambda: False)
    with _client() as client:
        res = client.get("/account-management")
        assert res.status_code == 200
        assert res.text.count('<body class="account-mode">') == 1
        for marker in ('id="hub-account"', 'id="hub-rules"', 'id="hub-init-hint"',
                       "在这里管理你的账户、密码和审查规则"):
            assert marker in res.text, f"管理页中枢缺少：{marker}"
        for deprecated in ("账户管理试用", "规则审核试用", "旧上传入口已停用"):
            assert deprecated not in res.text, f"管理页不得再出现：{deprecated}"


def test_full_workspace_still_serves_owned_workspace(monkeypatch):
    """c) 五开关全开：GET / 仍是 owned_workspace.html 那份文件的内容，
    不带账户模式标记。"""
    monkeypatch.setattr(store_module, "_ACCOUNT_MODE", "1")
    monkeypatch.setattr(owned_review_maintenance, "enabled", lambda: True)
    # 按字节比较：read_text() 会吞掉 \r，而响应正文保留原始行尾——
    # 文本全等在 CRLF 检出环境下会假失败
    expected = (main_module.STATIC_DIR / "owned_workspace.html").read_bytes()
    with _client() as client:
        res = client.get("/")
        assert res.status_code == 200
        assert res.content == expected
        assert "account-mode" not in res.text


def test_shell_fails_closed_without_body_tag(tmp_path, monkeypatch):
    """d1) index.html 里没有 <body>：宁可 500，不出「看起来能用、点了必 404」的页面。"""
    monkeypatch.setattr(main_module, "STATIC_DIR", tmp_path)
    monkeypatch.setattr(store_module, "_ACCOUNT_MODE", "1")
    (tmp_path / "index.html").write_text("<html><p>无 body 标记</p></html>", encoding="utf-8")
    with _client(raise_server_exceptions=False) as client:
        assert client.get("/account-management").status_code == 500


def test_shell_fails_closed_with_ambiguous_body_tag(tmp_path, monkeypatch):
    """d2) <body> 标记不唯一（无法可靠替换）：同样必须 500。"""
    monkeypatch.setattr(main_module, "STATIC_DIR", tmp_path)
    monkeypatch.setattr(store_module, "_ACCOUNT_MODE", "1")
    (tmp_path / "index.html").write_text("<body>一</body><body>二</body>", encoding="utf-8")
    with _client(raise_server_exceptions=False) as client:
        assert client.get("/account-management").status_code == 500
