"""完整回归注入探针（只读实证；**不写入任何可发布证据**）。

目的（codex 指令 2026-11-15）：
1. 探针 A：受控临时候选 A/B 经「临时 CONFIG_DIR 注入」进入**真实规则引擎**
   （run_checklist→load_checklist 校验链），证明**受控独立进程里
   procurement 的一次真实 run_checklist** 会随候选变化。**仅此而已**：
   不推广到全部测试/子进程，也不等于真实生产执行器（全量套件）的
   行为证明。
2. 探针 B：静态扫描 tests/ 中出现 CONFIG_DIR 字符串的测试文件——这只是
   **需要逐用例核实的线索**，不证明注入不生效或行为不变（例：命中文件
   里可能只是打印、或先复制配置再继承）；且子串扫描必有遗漏（间接引用、
   fixture 传参等不入清单），逐用例语义裁定交 codex。

隔离边界（如实，不声称零风险）：子进程环境白名单只排除常见**环境
凭据类**变量（模型密钥等）；APPDATA 放行 user site——user site 的
启动钩子、项目代码、网络访问都不在凭据隔离范围内；诊断输出可能含
本机路径。全部合成/临时数据；不 INSERT rule_full_regression_results、
不触碰任何生产表；子进程 finally kill+wait。本文件自身不属固定回归
集合（交接文档注明排除）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml
import pytest

_ROOT = Path(__file__).resolve().parents[1]

# 与金标 runner 同款 env 白名单（无模型密钥）；临时 STORE_DB_PATH 隔离。
# codex 三测修正：追加 APPDATA——Windows 上 Python user site 位于
# %APPDATA%\Python\PythonXY\site-packages，缺 APPDATA 时子进程定位
# user site 失败，user-site 依赖（PyYAML）即 ModuleNotFoundError。
# 隔离边界（如实）：白名单只排除常见**环境凭据类**变量；APPDATA 放行
# 的 user site 启动钩子、项目代码、网络访问不构成凭据/外发绝对隔离；
# 失败诊断输出可能含本机路径——不声称零风险。
_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
             "APPDATA")
_PROBE_ITEM_ID = "probe_injection"

# 子进程脚本：CONFIG_DIR 注入 → 真实引擎 run_checklist（走 load_checklist
# 校验链，即候选影响真实规则行为的同一入口）→ 输出各检查项判定
_PROBE_RUN_TEMPLATE = """
import json, sys
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services import checklist
checklist.CONFIG_DIR = Path(sys.argv[1])
from app.services.checklist import run_checklist
text = Path(sys.argv[2]).read_text(encoding="utf-8")
result = run_checklist(text, "procurement")
out = [{{"id": item["id"], "status": item["status"], "quote": item["quote"]}}
       for item in result["items"]]
Path(sys.argv[3]).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
"""


def _build_config_dir(tmp_path: Path, label: str, source: bytes, *,
                      probe_pattern: str | None) -> Path:
    """临时 CONFIG_DIR（目录名带 A/B 标签避免输出互覆）：复制全部现存
    品类配置（与金标 runner 同款），可选为 procurement 追加一个探针检查项
    （同款约束：existence 类 + 已存在评分分段 + 单一字面 pass 规则，
    须通过 load 期完整校验）。"""
    config_dir = tmp_path / label
    config_dir.mkdir(parents=True)
    repo_config = _ROOT / "config"
    for path in sorted(repo_config.glob("checklist_*.yaml")):
        (config_dir / path.name).write_bytes(path.read_bytes())
    if probe_pattern is not None:
        cfg = yaml.safe_load(source.decode("utf-8"))
        segments = (cfg.get("scorecard") or {}).get("segments") or []
        segment = str((cfg.get("items") or [{}])[0].get("segment")
                      or (segments[0].get("key") if segments else ""))
        assert segment, "基线配置缺少可用评分分段（探针前提失效）"
        cfg["items"].append({
            "id": _PROBE_ITEM_ID, "name": "注入探针", "description": "候选影响探针",
            "class": "existence", "segment": segment,
            "rules": {"pass": [{"pattern": probe_pattern}]},
        })
        target = config_dir / "checklist_procurement.yaml"
        target.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=True),
                          encoding="utf-8")
    return config_dir


def _run_probe_process(tmp_path: Path, config_dir: Path, fixture: Path) -> list[dict]:
    out = tmp_path / f"out-{config_dir.name}.json"
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    # codex 复测修正：不设 PYTHONNOUSERSITE——本机 PyYAML 装在 user site，
    # 设了会 ModuleNotFoundError（见交接文档依赖非隔离风险注记）；
    # API 密钥隔离靠白名单保持（密钥类变量不进子进程环境）
    env.update(PYTHONUTF8="1",
               STORE_DB_PATH=str(tmp_path / f"reviews-{config_dir.name}.sqlite"))
    script = _PROBE_RUN_TEMPLATE.format(root=str(_ROOT))
    script_file = tmp_path / f"probe-{config_dir.name}.py"
    script_file.write_text(script, encoding="utf-8")
    # codex 实测修正：子进程失败不能吞 stderr——stdout/stderr 落临时日志，
    # 非零退出时附限长尾部诊断（≤600 字符；内容为合成路径下的探针脚本
    # 报错，无敏感信息）
    stdout_log = tmp_path / f"probe-{config_dir.name}.stdout.log"
    stderr_log = tmp_path / f"probe-{config_dir.name}.stderr.log"
    proc = subprocess.Popen(
        [sys.executable, str(script_file), str(config_dir), str(fixture), str(out)],
        cwd=str(_ROOT), env=env, stdout=stdout_log.open("w", encoding="utf-8"),
        stderr=stderr_log.open("w", encoding="utf-8"))
    try:
        proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    if proc.returncode != 0:
        tails = []
        for log in (stderr_log, stdout_log):
            try:
                tails.append(f"{log.name} 尾部：\n"
                             f"{log.read_text(encoding='utf-8', errors='replace')[-600:]}")
            except OSError:
                pass
        pytest.fail(f"探针子进程（{config_dir.name}）失败（code={proc.returncode}）；\n"
                    + "\n".join(tails))
    return json.loads(out.read_text(encoding="utf-8"))


def test_probe_candidate_changes_real_rule_behavior(tmp_path):
    """探针 A：候选经临时 CONFIG_DIR 注入后，**受控独立进程里 procurement
    的一次真实 run_checklist** 行为随之变化（B 版探针检查项在真实 fixture
    上命中「通过」；A 版基线无此项；其余检查项判定一致）。
    结论边界：仅证明这一条注入链路在受控进程里生效——**不推广**到全部
    测试/子进程，也不构成真实生产执行器（全量套件）的行为证明。
    只读探针：不落任何生产表。"""
    from app.services.rule_snapshot import capture_rule_snapshot
    baseline = capture_rule_snapshot("procurement").config_bytes
    fixture = _ROOT / "fixtures" / "procurement_sample.txt"
    text = fixture.read_text(encoding="utf-8")
    # 探针词取自真实 fixture 的连续中文段（保证字面规则必然命中）；
    # 找不到则如实跳过，不伪造命中
    match = re.search(r"[一-龥]{4,}", text)
    if match is None:
        pytest.skip("fixture 无中文探针词，探针前提失效")
    word = match.group(0)
    config_a = _build_config_dir(tmp_path, "config-a", baseline, probe_pattern=None)
    config_b = _build_config_dir(tmp_path, "config-b", baseline,
                                 probe_pattern=re.escape(word))
    items_a = _run_probe_process(tmp_path, config_a, fixture)
    items_b = _run_probe_process(tmp_path, config_b, fixture)
    by_id_a = {item["id"]: item for item in items_a}
    by_id_b = {item["id"]: item for item in items_b}
    # 注入生效证明 ①：基线（A）无探针项，候选（B）经真实 load 链出现
    assert _PROBE_ITEM_ID not in by_id_a, "A 版不应含探针检查项"
    assert _PROBE_ITEM_ID in by_id_b, "候选检查项未进入真实引擎（注入链路失效）"
    # 注入生效证明 ②：探针项在真实 fixture 上「通过」（真实规则行为变化，
    # 非 collect 级假象）：quote 引句非空即来自真实命中坐标
    probe = by_id_b[_PROBE_ITEM_ID]
    assert probe["status"] == "通过", f"探针项判定异常：{probe}"
    assert probe["quote"], "探针项通过但无真实命中引句"
    # 注入生效证明 ③：单一检查项注入不扰动其余检查项判定
    rest_a = {k: v["status"] for k, v in by_id_a.items()}
    rest_b = {k: v["status"] for k, v in by_id_b.items() if k != _PROBE_ITEM_ID}
    assert rest_a == rest_b, f"候选注入扰动了既有检查项判定：{rest_a.keys() ^ rest_b.keys()}"


def test_probe_config_dir_override_inventory():
    """探针 B（静态线索扫描）：列出 tests/ 中出现 CONFIG_DIR 字符串的
    测试文件。**这只是需要逐用例核实的线索**——字符串命中不证明注入
    不生效或行为不变：例（codex 独立审核指正）test_candidate_workspace
    仅打印 CONFIG_DIR；test_rule_drafts 先复制配置目录（可能继承注入）。
    且子串扫描必有遗漏（间接引用、fixture 传参等不入清单）。清单打印
    供交接文档引用，逐用例语义裁定交 codex；不修改任何文件。"""
    hits: dict[str, list[str]] = {}
    for path in sorted((_ROOT / "tests").glob("*.py")):
        if path.name == Path(__file__).name:
            continue  # 探针自身不计入
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        marked = [f"{n + 1}: {line.strip()[:120]}"
                  for n, line in enumerate(lines) if "CONFIG_DIR" in line]
        if marked:
            hits[path.name] = marked
    # 清单非空只说明「值得逐用例核实」的线索存在；不据此断言任何
    # 套件「注入不生效/行为不变」——裁定在逐用例核实，不在此扫描
    assert hits, "未发现引用 CONFIG_DIR 的测试线索（请复核扫描口径）"
    print("\n[probe] 引用 CONFIG_DIR 的测试文件（线索，需逐用例核实）：")
    for name, lines in hits.items():
        print(f"[probe] {name}: {len(lines)} 处")
        for line in lines[:5]:
            print(f"[probe]   {line}")
    # 覆盖面结论（供完整回归范围设计，措辞按独立审核收窄）：目前仅实证
    # 「受控独立进程里 procurement 的一次真实 run_checklist 随候选变化」
    # （探针 A）；泛化到其他路径/套件/生产执行器**未证明**。上列文件与
    # 其余套件的语义分类=逐用例核实项（交 codex），不因本清单下结论。
