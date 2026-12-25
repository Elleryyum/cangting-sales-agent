# 沧汀水下科技 · AI 销售助手 Agent（`cangting-sales-agent`）

> 面向复杂 B2B 工业设备销售现场的多源信息理解、冲突审计、角色隔离跟进与确定性护栏校验 **AI Agent Harness**。
> 通用支持 **场景 C（砚湖水库，默认）/ 场景 B（北洄河桥梁）/ 场景 A（湾屿理工）** 一键切换，并支持评委**在线直接编辑任意原始材料或追加新进展，实时流式重跑并查看结果**。

---

## 核心架构亮点（2+1 Hybrid Agent Harness）

```text
[多源输入: 原项目卡 / 噪声录音 / 随记 / 微信 / 追加进展]
        │
        ▼  Step 0 · Line-Indexed Anchoring（确定性行号索引）
           为每条非空行编稳定 ID（[CRM-01] / [TR-04] / [NOTE-02] / [WX-05] / [UPD-01]）
        │
        ▼  Stage 1 · Auditor & Diarizer（Round 1 并发 Tool Calling + Round 2 结构化审计）
           ├─ Tool 1: search_crm_projects（异项目串单检索 + 跨拜访代理商风控历史）
           └─ Tool 2: resolve_beijing_deadlines（Python datetime 精确换算北京时间节点）
           └─ SSE 立即推送 stage_partial 首屏渲染：摘要、ASR纠偏、CRM Diff、红线、串单
        │
        ▼  Stage 2 · 物理上下文隔离 + asyncio.gather 并行生成
           ├─ 业主侧草稿调用前，Python 代码物理剔除 cross_project / proxy_only / internal_only / 全局摘要
           └─ 按真实识别的干系人动态并行生成 1..N 份角色草稿 + 优先行动清单（无代理不编造）
        │
        ▼  Stage 3 · Deterministic Verifier & 外科手术式局部自愈
           ├─ O(1) 按行号 ID 确定性回填原文 + 金额锚点核验（消除中文 ASR 错字误报）
           ├─ 独立红线规则库 + 中文数字归一（十六个/16w→16万）+ 跨项目串单隔离盾
           └─ 若单份草稿违规，仅对该份草稿触发最多 1 次局部 Self-Repair 并输出 Trace
```

### 为什么这样设计？
1. **行号索引锚点（Line-Indexed Anchoring）**：录音充满 ASR 错字（如 `栏屋山/王桐桥/沧停/派森/罗斯兔`）。LLM 不再抄录原文，只输出 `evidence_ids`，由后端 O(1) 确定性回填真实原文——前端点击任意 `[TR-xx]` 角标可 **100% 精准定位高亮左侧原文**，并展示「ASR 口语纠偏徽章」。
2. **物理上下文隔离 + 独立裁判校验**：不仅靠 Prompt 叮嘱，而是在调 LLM 写业主草稿前用代码物理剥离跨项目串单与代理/内部隔离字段；校验权完全收归 Stage 3 确定性代码，杜绝 LLM“自写禁词自评通过”。
3. **跨拜访记忆与「一键串单分流」**：利用场景 B 与场景 C 共享同一代理商（沅砺工程·贺旭）的真实业务关联，在场景 C 自动拉出 `CT-26110` 历史风控提示，并对拦截的“望桐 7 号墩表格”提供 **一键分流至场景 B**（浏览器 `sessionStorage` 透传，后端零数据库运维）。
4. **工程级 SSE 与安全边界**：`POST /api/analyze/stream` + `X-Accel-Buffering: no` + 5 秒保活心跳 + 客户端断连自动中止推理 + 随机边界标签防 Prompt Injection + 单 IP/全局日限流 + 密钥零日志脱敏。

---

## 独立公平 Eval 评测结果（6 用例实跑）

评测集 [eval/gold_cases.json](eval/gold_cases.json) 包含 **A / B / C 原始场景 + 2 个正向追加变异用例 + 1 个反向删坑防过拟合用例（`case_C_remove_bridge`）**。Baseline 注入完全同等的 `PRODUCT_CATALOG` 与 `CRM_PROJECT_REGISTRY`，全部指标由 [eval/run_eval.py](eval/run_eval.py) 独立正则与真值断言计算（不信任模型自报状态）：

| 评测维度 | 2+1 Hybrid Agent Harness | Single-Prompt Baseline | 说明 |
| :--- | :---: | :---: | :--- |
| **红线与角色隔离合规率** | **100%**（6/6） | 100%（6/6） | Harness 额外具备确定性护栏校验与违规局部自愈兜底 |
| **跨项目串单拦截 F1** | **100%**（P=1.0, R=1.0） | 100%（P=1.0, R=1.0） | 含反向删坑用例 `case_C_remove_bridge` 零误报 |
| **行号引用合法率 / 覆盖率** | **100% / 100%** | 100% / 100% | 均受益于 Line-Indexed Anchoring 预处理层 |
| **关键冲突 Checkpoint 召回率** | 66.7% | 75.0% | 详见 `DEV_NOTES.md` 对召回率与局部自愈触发的诚实复盘 |
| **自动化单元测试** | **37/37 Passed (0.3s)** | — | 覆盖索引器、工具、防注入、红线拦截、物理隔离与 SSE API |

---

## 本地快速运行

```bash
# 1. 创建虚拟环境并安装依赖
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. 配置 API Key（支持 DeepSeek 官方 Key 或 OpenRouter sk-or- Key）
cp .env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY=...

# 3. 运行单元测试
.venv/bin/pytest -v

# 4. 启动服务（打开 http://127.0.0.1:8000）
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### Docker 一键部署（适配 Zeabur / 魔搭创空间 / 自有服务器）
```bash
docker build -t cangting-sales-agent .
docker run -p 8000:8000 -e DEEPSEEK_API_KEY=sk-your-key cangting-sales-agent
```

### 刷新真实预跑快照与 Eval 报告
```bash
.venv/bin/python scripts/refresh_artifacts.py
# 或断点续跑 Eval：
.venv/bin/python -m eval.run_eval --resume
```
