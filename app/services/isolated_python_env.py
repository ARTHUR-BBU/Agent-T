"""回归沙箱子进程环境自给性助手（纯函数、无副作用；M1-D）。

问题（2026-11-24 真实全量回归实证）：沙箱配方散落多处且不自给——
直接子进程靠注入的 PYTHONPATH 能 import，但测试内部再起的孙进程自己
拼环境（-I 忽略 PYTHONPATH / 覆写 PYTHONPATH / 缺用户目录变量），注入
路径丢失 → import yaml 失败（本机 PyYAML 在 user site，Windows 非管理
员默认落点，部署机常见）。本模块是配方的**唯一真源**。

诚实边界：金丝雀只验「可导入」，不验版本一致——版本绑定是块 B 环境
封条（regression_environment.environment_sha256）的职责；白名单绝不
传任何密钥或配置类变量（*_API_KEY、ACCOUNT_DB_PATH 等一概不进沙箱）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import sysconfig
from collections.abc import Mapping, Sequence
from pathlib import Path

# 沙箱子进程环境白名单（单一权威）。每项理由：
_BASE_ALLOWLIST = (
    "PATH",           # 找解释器/子命令（原有 6 项：进程树控制最低需求）
    "SYSTEMROOT",     # Windows 系统目录（ctypes/winreg/网络栈初始化）
    "WINDIR",         # 同 SYSTEMROOT 的旧别名（部分库仍读）
    "COMSPEC",        # shell=True/批处理调用的解释器
    "PATHEXT",        # Windows 可执行扩展名解析
    "TEMP",           # 系统临时目录基线（随后被沙箱 temp_path 覆写）
    "TMP",            # 同上
    "USERPROFILE",    # 用户目录静态解析（site/sysconfig 展开依赖）
    "HOMEDRIVE",      # 用户目录拼接的另一半（HOME=HOMEDRIVE+HOMEPATH）
    "HOMEPATH",       # 同上
    "APPDATA",        # 漫游配置目录：非管理员 Windows pip 落点的 user site
                      # 在 %APPDATA%\Python\Python314\site-packages——本次
                      # 故障的直接根因面；playwright/Chromium 也读它
    "LOCALAPPDATA",   # 本地配置目录：playwright 浏览器在
                      # %LOCALAPPDATA%\ms-playwright，缺它 E2E 起不来
    "SYSTEMDRIVE",    # 部分工具用 %SYSTEMDRIVE% 拼系统路径
)
# 绝不传：*_API_KEY 等任何密钥、ACCOUNT_DB_PATH 等任何配置类变量——
# 沙箱只拿「找得到解释器和浏览器」所需的最低环境，不拿业务/凭据。

# 金丝雀导入清单：requirements.txt/requirements-lock.txt/requirements-dev.txt
# 运行时+测试依赖的**顶层导入名**（包名→导入名映射）：
#   PyYAML→yaml（本次故障主角）、fastapi→fastapi、uvicorn→uvicorn（E2E
#   起 uvicorn 失败面）、pydantic→pydantic、httpx→httpx、pytest→pytest
#   （测试依赖）、playwright→playwright（dev 依赖，E2E 浏览器）、
#   python-docx→docx、langgraph→langgraph、langchain-core→langchain_core。
#   python-multipart 无稳定顶层导入名，不列（其余包已覆盖真实故障面）。
_CANARY_IMPORTS = (
    "yaml", "fastapi", "uvicorn", "pydantic", "httpx",
    "pytest", "playwright", "docx", "langgraph", "langchain_core",
)


def python_import_paths(root: Path) -> list[str]:
    """沙箱/参考子进程的导入路径列表（root 固定首位）。

    用户 site 目录用 sysconfig **按 scheme 静态计算**
    （nt_user/posix_user——不受 PYTHONNOUSERSITE 影响；不用
    site.getusersitepackages()：它在 NOUSERSITE=1 的子进程里返回 None，
    正是本次故障链的一环）。purelib/platlib/用户 site 去重后仅保留
    is_dir() 的路径，按字符串排序（确定性）；root 无条件保留首位
    （调用方保证工作区存在——复制完成后才构造环境）。"""
    root = Path(root)
    candidates = {str(root)}
    for name in ("purelib", "platlib"):
        path = sysconfig.get_path(name)
        if path:
            candidates.add(path)
    user_scheme = "nt_user" if os.name == "nt" else "posix_user"
    user_site = sysconfig.get_path("purelib", scheme=user_scheme)
    if user_site:
        candidates.add(user_site)
    ordered = [str(root)]
    ordered.extend(sorted(candidate for candidate in candidates
                          if candidate != str(root)
                          and Path(candidate).is_dir()))
    return ordered


def isolated_python_env(root: Path, *, store_db_path: Path,
                        temp_path: Path,
                        extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """构造沙箱子进程环境（与 rcv 历史配方逐键等价，白名单按上述扩展）。

    步骤：按 _BASE_ALLOWLIST 从 os.environ 取存在项 → update 注入键
    （PYTHONPATH=python_import_paths(root)、PYTHONUTF8/PYTHONNOUSERSITE=1、
    PYTHONPYCACHEPREFIX=temp_path/pycache、STORE_DB_PATH、TEMP/TMP=
    temp_path）→ extra 覆写（调用方专属键，如 AGENT_RULE_CANDIDATE_CHECK、
    PYTEST_DISABLE_PLUGIN_AUTOLOAD）。每次现算（不缓存），杜绝过期快照。"""
    env = {key: os.environ[key] for key in _BASE_ALLOWLIST if key in os.environ}
    temp_path = Path(temp_path)
    env.update(
        PYTHONPATH=os.pathsep.join(python_import_paths(root)),
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
        PYTHONPYCACHEPREFIX=str(temp_path / "pycache"),
        STORE_DB_PATH=str(store_db_path),
        TEMP=str(temp_path),
        TMP=str(temp_path),
    )
    if extra:
        env.update(extra)
    return env


def assert_environment_self_contained(env: Mapping[str, str],
                                      import_names: Sequence[str],
                                      ) -> None:
    """金丝雀：以「自拼环境的孙进程视角」验证依赖可导入（fail-closed）。

    去掉 PYTHONPATH 与 PYTHONNOUSERSITE 后用 sys.executable 跑
    `import ...`——该副本 = 测试内部再起的孙进程看到的环境（只能靠
    Python 自身 site 机制找包）。非 0 退出即 RuntimeError，几秒内以明确
    原因失败，而不是烧 2 小时真实全量后留下 20 个看不懂的失败
    （2026-11-24 实测 7151s 后才发现 import yaml 失败）。只验「可导入」，
    不验版本一致（版本绑定=块 B 环境封条职责）。"""
    probe = {key: value for key, value in env.items()
             if key not in ("PYTHONPATH", "PYTHONNOUSERSITE")}
    names = ", ".join(import_names)
    try:
        result = subprocess.run(
            [sys.executable, "-c", f"import {names}"],
            env=probe, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=60, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "回归环境不自给（孙进程视角）：金丝雀导入超时（60s）——"
            f"导入清单：{names}") from exc
    if result.returncode != 0:
        stderr_tail = result.stderr.decode("utf-8", "replace")[-300:]
        raise RuntimeError(
            "回归环境不自给（孙进程视角）: "
            f"{stderr_tail}，缺少的依赖须装进该解释器可发现的 site 目录"
            "（非管理员 Windows 默认 user site 可用，但需 APPDATA 等变量"
            "在白名单内）")
