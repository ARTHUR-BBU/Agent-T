# MCP 引擎层骨架（T5 第一刀）

把通用引擎层的判定逻辑封装为 MCP Server，供外部 AI Agent（智谱 MA 等）调用。
对应立项计划 v0.2 §二「通用引擎层」与 §四工程条件。**本仓库为主实现**，
同目录镜像说明见主仓 README 附录（如另行入库）。

## 工具清单（第一批 3 个，全部零 LLM、确定性规则逻辑）

| 工具 | 入参 | 返回 | 封装的服务层纯函数 |
|---|---|---|---|
| `anchor_quote` | `{text, quote}` | 坐标 `start/end` + 核验态 `verified/ambiguous/missing` + 文档版本指纹 + 稳定 `evidence_id` | `app/services/evidence.py::build_evidence`（内含 `locate_quote_span`） |
| `semantic_gate_l1` | `{text, start, end}` | 三档判定 `reject/low_conf/pass` + 理由 + 形态特征 | `app/services/semantic_gate.py::gate_fallback_evidence` |
| `scan_consistency` | `{text}` | 同主题期限数值冲突清单（不下发档位，观察素材） | `app/services/consistency_scan.py::scan_clauses` |

输入输出契约全部过 Pydantic Schema（`app/mcp_server/contract.py`）——仓库
「外部输出必须过 Schema 校验」铁律同样适用于 MCP 边界。入参文本上限
200 万字符（防误传超大文档 + 防整包拉取）。

## 启动方式

```bash
# stdio（本地 agent 子进程调用；无需 token）
python -m app.mcp_server.server --transport stdio

# HTTP（streamable-http；强制 Bearer token，未配置拒绝启动）
AGENT_T_MCP_TOKEN=<你的token> python -m app.mcp_server.server --transport http --port 8410
```

- HTTP 默认绑 `127.0.0.1:8410`（避开生产 8000）；公网部署时换绑定地址+反向代理。
- `GET /health` 探活豁免鉴权；其余路径一律 `Authorization: Bearer <AGENT_T_MCP_TOKEN>`。

## 鉴权口径

- token 只存服务端环境变量 `AGENT_T_MCP_TOKEN`，不进代码、不用任何前端可见前缀；
- HTTP 未配置 token **启动即拒绝**（fail-closed，同 `app/auth.py` 肉饼审计纪律：
  认证静默失效 = 判定入口裸奔给公网）；
- 逐请求读环境变量并 `secrets.compare_digest` 常时比较，token 重启生效；
- stdio 形态无 token（本地子进程与本地用户同一信任边界）。

## 资产外放边界（老钱裁决 2026-12-24 选 C：词表留服务端）

- `scan_consistency` 的主题锚点词表（服务端资产）**不出现在返回值**：主题以
  稳定不透明 `topic-xxxxxx` 标识（sha256 前 6 位，跨调用一致可去重），
  note 为不含词表的通用话术；
- 引擎判定逻辑（词表、正则、误报修复经验）全部留在服务端，客户端只能调用；
- 工具返回中的 `quote`/坐标均引自调用方自己上传的文本，不构成词表泄漏。

## 验证记录

- 真实 stdio 进程调用记录：`probes/mcp-skeleton/transcript-*.json`
  （探针：`python -X utf8 probes/mcp-skeleton/run_probe.py`，机械判据 PASS）；
- HTTP 真机冒烟：`probes/mcp-skeleton/http-smoke-20270101.json`
  （health 200 / 无 token 401 / 错 token 401 / 对 token ping 200）；
- 单测：`tests/test_mcp_engine_skeleton.py`（12 项，含每工具至少一测 + 契约
  校验 + fail-closed 鉴权）。

## 边界声明：哪些能力没进骨架

- **零 LLM**：封装的是确定性引擎逻辑；语义闸 L2（LLM 批量辅助）、模型审查、
  档位判定一律未暴露；
- **未封装**：异议框架、评分卡、缺失条款检查、品类包层（38 条清单+七段评分
  配置）——第二批候选，待试点读数；
- **docx 未直接支持**：入参为纯文本（text）；docx 解析（python-docx/docling）
  留在调用方侧，骨架只收解析后的文本；
- **词表不可增删**：工具是只读封装，无任何写路径；
- **锁文件为手工增补**：`requirements-lock.txt` 新增 4 个 pin 未整卷重生成，
  统一锁刷新时并入。

## ⚠️ 限频未做——公网开放前必须补（硬前置，不是可选项）

现状：每个合法 token 都能以任意速率无限次调用全部工具，没有每 token 限频、
没有日调用量上限、没有异常速率熔断。

不补就上公网的后果（对应老钱服务条款配套第 2 条「每 token 限频防整包爬走」）：

1. **整包爬取面**：攻击方持一个合法 token 即可高频枚举输入，用工具输出差分
   反推服务端判定规则与词表——词表是唯一护城河（老钱裁决选 C 的前提就是
   「不下发就不可提取」），限频是该前提在工程侧的承重墙；
2. **费用与可用性放大**：无调用上限意味着一个失控/恶意的调用方可以打满服务
   资源，殃及所有其他 token 的可用性；
3. **审计无法追责**：没有速率基线，异常调用模式无从识别与取证。

补齐口径（第二批实施时落）：每 token 滑动窗口限频（阈值待试点读数定）+
日配额上限 + 超限 429 返回 + 限频计数器留审计账。**在限频落地之前，HTTP
形态只允许绑 127.0.0.1 或内网，不得经反向代理暴露公网。**

## 依赖选型

官方 MCP Python SDK `mcp>=2.4.1`（v2 API：`MCPServer`；v1 的 `FastMCP` 已
改名，勿混用）。新增传递依赖 4 包（mcp / mcp-types / opentelemetry-api /
pyjwt），均已在 requirements-lock.txt 登记。
