"""回归执行环境绑定（M1 块 B）：解释器 + 三方包清单实拍与指纹。

设计基调（审核派活原文）：给正式回归的「考场环境」封条——任务开始时
把解释器和三方包清单拍照留档并算指纹，结束时再拍一张，两张不一致 =
证据失格（漂移核验语义，与输入清单漂移同级，不新造废弃类别）。

实现口径：
- `capture_environment_manifest()` **每次实拍**（不做任何缓存——缓存
  快照会过期，杜绝对照旧照片放行）；同环境两次调用产出相同 digest
  （确定性：明细经规范化 JSON 序列化后哈希）；
- distributions 全量来自 importlib.metadata（name 小写归一 + version，
  按 name 排序）；digest 由**服务端本模块**计算，调用方无法注入摘要；
- 明细 + `environment_sha256` 一并返回，供 evidence_json 落库与比对。

诚实边界（docstring 即合同，不夸大）：
- 依赖清单绑定已实现；解释器可执行文件哈希 + 三方包清单快照，**不含
  OS 层与文件系统外的环境差异**（环境变量/DLL/注册表/网络配置等不在
  封条内）；
- distributions 基于已安装发行版的元数据（importlib.metadata），**不
  证明运行期实际加载版本**（sys.path 注入、同名模块遮蔽等元数据之外的
  差异不在此封条内）；
- 本模块不做角色门禁、无 HTTP 路由（证据绑定发生在
  rule_full_regression_service 既有事务链内，角色面沿用该链路）。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

# executable 哈希分块大小（可执行文件可达数十 MB，流式避免整读驻留）
_READ_CHUNK_BYTES = 1 << 20


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_READ_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture_environment_manifest() -> dict[str, Any]:
    """实拍当前解释器与三方包环境，返回明细 + `environment_sha256`。

    明细字段：python_version（sys.version_info 分段）、python_executable、
    executable_sha256（sys.executable 文件字节 SHA256）、platform、
    distributions（[[name(小写), version], ...] 按 name 排序）。
    规范化 JSON（sort_keys + ensure_ascii）整体哈希 → digest；明细不含
    digest 自身（避免自引用）。任何实拍失败（可执行文件不可读等）
    RuntimeError fail-closed——拍不成封条就不放行，不给「环境未知」
    留正式通道。"""
    import importlib.metadata as metadata

    executable = Path(sys.executable)
    try:
        executable_sha256 = _file_sha256(executable)
    except OSError as exc:
        raise RuntimeError(
            "回归环境封条失败：解释器可执行文件不可读（fail-closed）") from exc
    distributions: list[list[str]] = []
    for dist in metadata.distributions():
        try:
            name = dist.name
            version = dist.version or ""
        except (KeyError, AttributeError):
            # 元数据缺 Name 的发行版无法稳定归一——如实跳过并明示，
            # 不捏造占位名（占位名会让两次拍摄出现同形伪行）
            continue
        if not name:
            continue
        distributions.append([name.lower(), version])
    distributions.sort()
    detail: dict[str, Any] = {
        "python_version": {
            "major": sys.version_info.major,
            "minor": sys.version_info.minor,
            "micro": sys.version_info.micro,
            "releaselevel": sys.version_info.releaselevel,
            "serial": sys.version_info.serial,
        },
        "python_executable": str(executable),
        "executable_sha256": executable_sha256,
        "platform": sys.platform,
        "distributions": distributions,
    }
    payload = json.dumps(detail, sort_keys=True, ensure_ascii=True,
                         separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {**detail, "environment_sha256": digest}
