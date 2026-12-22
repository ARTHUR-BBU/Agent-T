# 部署与开发工作区分离设计 v1.0

> 2026-12-22 老板正式立项。起因：#201 P1 验尸发现生产 uvicorn 直接以
> 开发工作区为代码目录（start-server.cmd `cd /d F:\合同审查Agent\Agent-T`），
> 开发侧每次切分支=线上静态资源跟着翻版本（Python 进程代码因启动时
> 加载不受影响，但静态 JS/模板按磁盘实时读取）——「线上内容不可信」。

## 一、目标与非目标

**目标**
1. 生产代码目录与开发工作区物理隔离，生产只认 main
2. 更新/回滚流程有记录、可审计、窗口最短
3. 数据目录 F:\agent-t-data（SQLite WAL/账户库/日志/启动脚本）**零迁移**

**非目标**
- 不引入 Docker/服务化（方案C 本机直跑形态不变）
- 不做独立 Python 环境（无 .venv 是既定事实，系统解释器同一份=依赖漂移风险为零）
- 不做自动部署/CI-CD（单机手动更新，流程留痕即可）

## 二、目录布局

```
F:\合同审查Agent\Agent-T      ← 开发工作区（现状不动，随便切分支）
F:\agent-t-deploy\Agent-T     ← 新：生产代码目录（独立 clone，只认 origin/main）
F:\agent-t-data\              ← 数据目录（不动）：accounts.sqlite*/shared.sqlite/
                                 start-server.cmd/server.log/…
```

生产目录纪律：
- 唯一写入方式 = `git fetch origin && git reset --hard origin/main`（或回滚到指定 sha）
- 禁止在生产目录手工改任何文件、禁止切任何非 main 分支
- 首次建立：`git clone https://github.com/ARTHUR-BBU/Agent-T F:\agent-t-deploy\Agent-T`

## 三、start-server.cmd 改造（唯一改动点：cd 行）

```bat
rem 旧：cd /d F:\合同审查Agent\Agent-T
cd /d F:\agent-t-deploy\Agent-T
```

其余（数据目录 env、模型、限流预算）逐字不动。脚本在数据目录、仓库之外，
不进版本控制，改动在执行窗口完成。

## 四、更新流程（每次发版执行，全程 <2 分钟停机）

1. 前置：main CI 双绿 + PR 全合并 + 测试端放行（现有门禁不变）
2. `taskkill` 停 uvicorn（按 8000 端口 OwningProcess）
3. 更新生产目录（**每条 git 命令都显式带 -C**——#202 codex P1 整改：
   `-C` 只作用于单条调用，`&&` 链里第二条会落到当前目录=开发区，
   reset --hard 会清掉开发区改动且生产根本没更新）：
   ```
   git -C F:\agent-t-deploy\Agent-T fetch origin
   git -C F:\agent-t-deploy\Agent-T reset --hard origin/main
   ```
4. `cmd /c start /min cmd /c F:\agent-t-data\start-server.cmd`
5. 验收：`curl http://127.0.0.1:8000/health` 200 → 登录页 200 → 详情页打开
   → `git -C F:\agent-t-deploy\Agent-T log --oneline -1` 核对 sha 与预期一致
6. 留痕：追加一行到 `F:\agent-t-data\deploy-log.md`：
   `2026-12-22 HH:MM | <sha 前 7 位> | 更新 | 操作人`

## 五、回滚流程

1. 停服（同上）
2. `git -C F:\agent-t-deploy\Agent-T reset --hard <上一个 sha>`
   （sha 从 deploy-log.md 上一行取；同样显式带 -C，同 #202 codex P1 整改）
3. 启动 + health 验收 + 留痕（操作列写「回滚」）

回滚不依赖任何远端操作——生产目录自带完整 git 历史（clone 全量），
离线可回。

## 六、风险与对策

| 风险 | 对策 |
|---|---|
| 切换当天双目录并存，端口被旧进程占用 | 步骤 2 先停旧进程再改 cd 行，顺序固定 |
| **.env 配置漂移（测试线必补项，2026-12-22）**：.env 不进版本控制（untracked+ignored），独立 clone 不自带——独立 clone 后生产读不到 ZHIPU/DEEPSEEK 等配置，切换当天即配置漂移 | 执行窗口步骤加「复制 .env 到生产目录」；此后任何 .env 改动必须同步生产份并在 deploy-log 留痕 |
| 生产目录被误当成开发目录改码 | 目录名 + README 提示牌；纪律写进本文档并入 CLAUDE.md 操作红线 |
| 回滚后忘留痕导致账实不符 | 流程第 6 步为必选项，审计查 deploy-log 连续性 |
| 系统 Python 升级影响两侧 | 同一解释器本来共享，风险不变；升级动作照旧走验证流程 |

## 七、执行窗口

四 PR（#196/#197/#199/#200）+ #201 全合并后，与「按干净 main 重启生产」
合并为**同一次停机**执行（老板批示：窗口压到最短）。步骤：
建目录 clone → **复制 .env 到生产目录** → 改 start-server.cmd cd 行 →
停服 → 启动 → 三连验收（含 LLM 配置生效核验）→ 留痕。
