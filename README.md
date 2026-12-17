# IE 智能协作与知识问答系统（IE Intelligent System）

面向制造/服装企业工业工程（IE）部门的**内部文件协作、Excel 工序表无损修改追踪、受控只读 NL2SQL 与版本联动 RAG 知识问答平台**。

在不改变一线工程师现有 Excel 工作习惯的前提下，将分散的工序表、工艺单与 SOP 文档沉淀为可追溯、可检索、可审计的企业级知识底座。

## 35 秒看懂项目

工序 21 的工时从 37 秒改为 32 秒，如何查清这次变更？视频演示了文件检出、版本对比、Excel 记录导出和操作审计，并用示意图讲解只读 SQL 查询与文档检索。

[![项目演示动图，点击下载 720p 视频](docs/media/ie-preview.gif)](https://github.com/x20050402-create/ie-intelligent-system/raw/refs/heads/main/docs/media/ie-intro.mp4)

[下载完整视频（MP4 · 720p · 4.5 MB）](https://github.com/x20050402-create/ie-intelligent-system/raw/refs/heads/main/docs/media/ie-intro.mp4)

---

## 核心功能与技术亮点

### 1. 团队协作与精细化权限底座
- **账号安全体系**：`Argon2id` 密码哈希、Access/Refresh 双令牌 + `token_version` 原子会话吊销、5 次错密锁定 15 分钟、首次登录强制改密、管理员 CLI 密码重置（`deploy/scripts/reset_admin_pwd.py`）。
- **10 项动态权限开关**：支持针对每个成员动态开启/关闭文件查看、下载、上传、发版、建目录、重命名/移动、删除、历史查看/恢复、AI 只读查询，接口实时鉴权。
- **不可变版本与检出锁定**：文件内容按 SHA-256 存为不可变 `.bin`；编辑前检出锁定（并发操作拦截返回 `423 Locked`），支持历史版本无损恢复为新版本、30 天回收站与全链路中文操作审计日志。

### 2. Excel `车间` 工序表无损 Diff 与导出
- **智能选表与校验**：自动排除 `车间初稿` 与 `系统修改记录`，按数值推荐正式工作表（`车间 (n)` 优先），支持多品牌/中英文款号与 `D3` 客户款号一致性提醒。
- **三阶段确定性行匹配 & 共享公式降噪**：
  1. 同工序号 `备用工序N` 空槽位转换优先识别；
  2. 唯一非空工序号精确匹配（重复/空号不跨行强配，标记 `MANUAL_CHECK`）；
  3. 归一化 `部位 + 工种` 一致且 `SequenceMatcher >= 0.75` 严格 1 对 1 贪心识别 `SUSPECT_OP_NO_CHANGE`（网页端支持人工确认/驳回与补充修改原因）。
  - 过滤 Excel 共享公式 `<shared si=...>` 索引偏移噪点，实现 0 噪点精准对比。
- **ZIP/XML 原样保留导出**：动态生成默认隐藏的 `系统修改记录` 工作表并导出副本，完整保留原工作簿所有工作表、公式、样式、合并单元格与隐藏列，且零修改原始文件。

### 3. 受控只读 NL2SQL + 版本联动 RAG + 离线 OCR
- **受控只读 NL2SQL**：
  - 仅向大模型暴露受控只读视图（`v_active_style_sheets` / `v_active_style_operations`）；
  - `sqlglot` AST 语法树白名单校验（仅允许单条 `SELECT`）+ PostgreSQL `ie_readonly` 角色隔离 + `REPEATABLE READ` 同快照主查询与聚合/非聚合溯源提取（`LIMIT 200`、5 秒超时）。
- **版本联动 RAG 与离线 OCR**：
  - PDF（集成纯离线 CPU 推理 `RapidOCR` 识别扫描件，保留页码）与 Word（保留章节标题）切片后写入 `pgvector(1024)` HNSW + `pg_trgm` GIN 混合检索；
  - 后台 `async_jobs` 采用 `SKIP LOCKED` + `claim_token` 栅栏与 `files FOR UPDATE` 原子切换新旧版本索引，确保新版本就绪前旧版本持续可用。
- **混合编排与数据安全红线**：支持 `AUTO / SQL / RAG / HYBRID` 四种模式、双源引用与 `index_warnings` 告警；内置未获批外部 LLM API 外发拦截开关（支持本地 Ollama / 内网 vLLM）。

### 4. 同批次一致性备份与恢复
- 严格遵循 PostgreSQL 16 `pg_export_snapshot()` 生命周期：保持只读快照事务打开至 `pg_dump --snapshot` 接管，同快照导出 `protection_manifest` 保护清单，备份期间自动暂缓清单内文件的永久删除与回收站到期清理，支持同 `batch_id` 100% SHA-256 对齐恢复演练（`deploy/scripts/backup.sh` / `deploy/scripts/restore.sh`）。

---

## 技术栈

| 层级 | 技术选型 |
|---|---|
| **前端** | Next.js 16 (App Router) + TypeScript |
| **后端** | FastAPI + SQLAlchemy 2.0 + Alembic + Pydantic v2 |
| **数据库 & 向量检索** | PostgreSQL 16 + `pgvector` (1024d HNSW) + `pg_trgm` + `pgcrypto` |
| **文档与安全解析** | `openpyxl` + `sqlglot` + `PyMuPDF` + `python-docx` + `RapidOCR` |
| **模型接入** | OpenAI 兼容抽象层（支持内网 Ollama / vLLM、离线测试桩） |
| **部署与网关** | Docker Compose + Nginx（52MB 上传限流与反向代理） |

---

## 快速启动

### 1. 准备环境变量
```bash
cp .env.example .env
# 填写 POSTGRES_PASSWORD、POSTGRES_READONLY_PASSWORD 与 JWT_SECRET（>= 32 字节）
```

### 2. 启动全部容器
```bash
docker compose up -d --build
```
启动后访问 `http://127.0.0.1:8080`（健康检查接口：`GET /api/v1/health`）。

### 3. 首次初始化 `ie_readonly` 密码与管理员
详细步骤（含管理员初始化、本地 Ollama 接入、`backup.sh` / `restore.sh` 与双端口隔离调试）请参考 [OPS_MANUAL.md](./OPS_MANUAL.md)。

---

## 自动化测试

项目内置覆盖认证权限、检出锁定/回收站、Excel Diff/保真导出、受控 NL2SQL、RAG 栅栏与同批次备份恢复的 **91 项集成测试**（需连接一次性 PostgreSQL 16 + `pgvector` 实例）：

```bash
IE_TEST_POSTGRES=1 python3 -B -m unittest discover -s tests -v
```
