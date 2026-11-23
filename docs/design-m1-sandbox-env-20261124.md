# M1-D 设计：回归沙箱子进程环境「自给性」修复（2026-11-24）

## 问题（Hermes 实证，不再推断）

真实全量回归（2302 项，7151s）passed=False：1966 过 / 20 挂 / 7 skip / 309
未报告。20 挂里 17 个是 test_account_review_migration（可信库结构生成失败），
E2E 起 uvicorn 失败（import yaml → ModuleNotFoundError）。本机 PyYAML 在
user site（%APPDATA%\Python\Python314\site-packages）——Windows 非管理员
pip 默认落点，部署机常见，非本机怪癖。

## 根因

沙箱配方散落 10 处且不自给：直接子进程靠注入 PYTHONPATH 能 import，但
孙进程自己拼环境——(a) account_review_migration._reference 用 -I -S 并靠
site.getusersitepackages() 算用户目录，它在 NOUSERSITE=1 子进程里返回
None；(b) test_frontend_e2e 覆写 PYTHONPATH 丢全部注入路径；(c) 白名单缺
USERPROFILE/APPDATA/LOCALAPPDATA，静态算用户目录、playwright 找浏览器都
做不到。

## 修复

- 新模块 `app/services/isolated_python_env.py` = **配方唯一真源**（纯函数）：
  白名单 13 键（新增 7 键：用户目录静态解析 + playwright 浏览器定位）；
  `python_import_paths`——user site 用 sysconfig 按 scheme 静态计算（不受
  NOUSERSITE 影响）；`isolated_python_env`——逐键等价收编两处 rcv 配方；
  `assert_environment_self_contained`——**金丝雀**：去掉 PYTHONPATH 后以
  孙进程视角 `import 运行时依赖清单`，失败即 RuntimeError（几秒内明确
  失败，不再烧 2 小时后留 20 个看不懂的挂）。
- 产品接线：rcv 金标/完整回归两处（extra 传原有专属键）+ 迁移参考
  _reference（保留 -I -S 与 argv 注入，只换 imports 计算）。
- 测试侧 8 文件收编同一配方；新测试 test_isolated_python_env.py 5 条
  （含去 PYTHONPATH 后孙进程 `import yaml` 直击故障复现）。

## 边界如实

金丝雀只验「可导入」，不验版本一致——版本绑定是块 B 环境封条
（regression_environment.environment_sha256）职责；白名单新增项不传任何
密钥/配置类变量（有负例测试钉死）。

## 交付机说明

非管理员 Windows 依赖默认落 user site——白名单含 APPDATA 等即可自给；
是否改用 venv 收敛部署形态，留 M3 零启动终验决策，本块不改部署。
