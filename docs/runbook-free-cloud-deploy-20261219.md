# 免费云部署手册（Oracle Cloud 永久免费档）+ 上线验收清单

> 2026-12-19 编制。背景：阿里云实例费用到期，生产需迁新宿主；选型结论与依据见
> 记忆档案 deploy-cloud-free（调研于 2026-12-18）。

## 一、为什么是 Oracle Cloud Always Free

| 方案 | 免费额度 | 常驻 | 持久盘 | 结论 |
|---|---|---|---|---|
| **Oracle Always Free（ARM A1）** | 2-4 OCPU / 12-24GB / 200GB 块存储 / 10TB 月流量 | ✅ | ✅ | **推荐**：兼容 SQLite WAL（同机文件系统）+ Docker + 宿主卷 |
| Fly.io | 新组织免费额度已取消（PAYG，<$5 豁免） | ✅ | 收费 | 不算免费 |
| Render / Zeabur 免费档 | 有 | ❌ 闲置休眠 | ❌ | 账户库数据会丢，不可用 |
| Railway | 仅一次性试用金 | - | - | 不是长期方案 |
| 国内云新用户试用 | 1-3 个月 | ✅ | ✅ | 到期重演本次事故，只作过渡 |

## 二、注册（老板亲自办，约 30 分钟）

1. 打开 https://www.oracle.com/cloud/free/ → Start for free。
2. 填邮箱→验证→注册信息：**Home Region 选「Singapore」或「Japan East」**
   （对中国大陆访问延迟友好；**选定后不可改**，慎重）。
3. 需要一张支持外币的信用卡/借记卡做验证（会有一次性小额预授权，随后退回）。
4. 注册审核可能 1-24 小时；通过后登录 OCI 控制台。

## 三、开通与初始化（注册通过后，我可远程指导或代操作大部分）

1. Compute → Create Instance：镜像 Ubuntu 22.04，Shape 选 **Ampere A1**（2 OCPU/12GB
   起步，Always Free 上限内），启动卷 50GB。
2. 安全组/网络安全列表：放行 22（SSH）+ 80/443（HTTP/HTTPS）。
3. SSH 登录后安装 Docker：
   `curl -fsSL https://get.docker.com | sh && sudo usermod -aG docker $USER`
4. 拉代码：`git clone https://github.com/ARTHUR-BBU/Agent-T && cd Agent-T`
5. 起服务（参照 agent-t-deploy-status 档案红线：必须 `-f Dockerfile.server`，
   根 Dockerfile 是 HF 演示镜；runner 须 `--server-db`；数据落宿主卷）：
   ```bash
   mkdir -p /opt/agent-t-data
   docker build -f Dockerfile.server -t agent-t:49a30dd .
   docker run -d --name agent-t --restart unless-stopped \
     -p 80:8000 -v /opt/agent-t-data:/data \
     agent-t:49a30dd <runner 参数，含 --server-db 与各 env>
   ```
6. 域名+HTTPS：可先用裸 IP 验收；正式域名建议 Cloudflare 免费档套 HTTPS。

## 四、数据迁移（如需保留旧生产数据）

- 旧阿里云实例若还能开机：停服→拷贝账户库（ACCOUNT_DB_PATH 指向的 sqlite）+
  共享库→新宿主 /opt/agent-t-data。**实例已到期无法开机则从零起**（当前生产
  本就是试验口径，重建成本低——老板拍板选一）。

## 五、上线验收清单（切换前必过，沿用既定门禁）

- [ ] 联合验收：同账号真实浏览器走通 补写/追问/修改建议/刷新回看/Word 导出
      （真服务端 E2E `test_real_account_decisions_ask_revision_survive_refresh_
      reopen_and_export` 已自动化覆盖，49a30dd 上全绿）+ 另一账号隔离（后端
      所有权测试覆盖）
- [ ] **旧镜像回滚演练**（codex 三次点名）：旧容器镜像保留 + 回滚步骤演练
      一遍；注意新表（owned_revision_requests 等）不在旧镜像清理清单，
      回滚期会留孤儿行——演练时验证旧代码对多出的表无感知
- [ ] 完整移动端联验（手机浏览器过一遍主流程）
- [ ] 能力对照表签认（老板）
- [ ] 开 PR：owned-full-capability → main，CI（pytest+lint）绿 + 审计链齐全
- [ ] 生产切换 + 旧容器保留观察一周

## 六、回滚预案

- 新版本异常：`docker stop agent-t && docker run ... 旧镜像tag`（数据卷不动）。
- 旧代码对新表无写入无清理，回滚期孤儿行在恢复新版后仍可读（schema 兼容
  已有升级路径测试覆盖）。
