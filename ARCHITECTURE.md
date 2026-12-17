# IE 智能系统技术架构方案（ARCHITECTURE.md）

**文档版本：** V1.0  
**文档状态：** 待产品负责人确认、待 Codex 技术审查  
**上游依据：** [PROJECT_BRIEF.md](file:///mnt/d/projects/ie-system/PROJECT_BRIEF.md)  
**适用范围：** 第一阶段试点上线（2027-02-04 前交付：M1 协作底座 + M2 Excel 追踪 + M3 SQL/RAG/混合查询）

---

## 1. 架构设计总览

### 1.1 核心架构选型：模块化单体（Modular Monolith）
考虑到 **2 个月总工期**、**5 人内网试点规模**以及**文件版本、Excel 解析、SQL 入库与 RAG 索引之间的强联动要求**，系统采用 **前后端分离 + 后端模块化单体** 架构，不拆分为微服务：
- **开发与部署简单**：单一 Docker Compose 编排即可在内网服务器一键启停，无跨服务网络开销与分布式事务复杂度。
- **事务一致性强**：文件发布新版本、写入版本元数据、记录审计日志、更新当前有效工序表可在同一 PostgreSQL 数据库事务内完成。
- **扩展性预留**：后端按领域模块清晰解耦，核心表预留 `department_id`（默认归属 IE 部门），未来可扩展至其他企业部门。

### 1.2 系统部署拓扑（Docker Compose）

```text
[企业内网浏览器 (5人)]
         │  HTTP / HTTPS (内网端口)
         ▼
┌─────────────────────────────────────────┐
│  Nginx (反向代理 / 静态资源 / 上传限流)   │
└──────────┬──────────────────┬───────────┘
           │                  │ /api/*
           ▼                  ▼
┌──────────────────┐ ┌──────────────────────────────┐
│  Next.js 前端    │ │  FastAPI 后端 (模块化单体)    │
│  (App Router)    │ │  - Auth & Permission         │
└──────────────────┘ │  - File & Lock & Version     │
                     │  - Excel Parser & Diff       │
                     │  - SQL Ingestion & NL2SQL    │
                     │  - RAG Indexer & Hybrid QA   │
                     │  - Lightweight Worker (DB队列)│
                     └──────┬──────────────┬────────┘
                            │              │
                            ▼              ▼
             ┌──────────────────┐  ┌────────────────────┐
             │ PostgreSQL 16    │  │ 本地/挂载文件存储卷  │
             │ + pgvector       │  │ /data/ie-files     │
             │ (元数据/工序/向量)│  │ (原始文件不可变存储)│
             └────────┬─────────┘  └─────────┬──────────┘
                      │ 每日定时备份           │
                      ▼                      ▼
             ┌──────────────────────────────────────────┐
             │        独立备份存储卷 /data/ie-backups     │
             └──────────────────────────────────────────┘
```

### 1.3 技术栈定型建议

| 层级 | 选型 | 说明 |
|---|---|---|
| 反向代理 | Nginx | 统一入口、50MB 上传限制配置、内网 HTTPS 终端 |
| 前端 | Next.js (TypeScript) + Tailwind CSS | 账号权限管理、款号目录、版本/检出交互、Diff 表格展示、AI 问答工作台 |
| 后端 | Python 3.11+ / FastAPI + SQLAlchemy 2.0 + Pydantic v2 | 业务逻辑、权限拦截、文件流式传输、AI 编排 |
| Excel 引擎 | `openpyxl`（辅以 `lxml` 只读 XML 校验） | 解析 `车间` 表、过滤 `<shared si=...>` 噪音、生成隐藏 `系统修改记录` 副本 |
| 文档解析 | `pymupdf` (PDF) + `python-docx` (Word) | 提取页码、段落、标题结构用于 RAG 切片 |
| 数据库与向量 | PostgreSQL 16 + `pgvector` + `pg_trgm` | 业务数据、审计日志、工序 SQL、向量检索与关键词混合检索 |
| 异步任务 | FastAPI 后台任务 + PostgreSQL `async_jobs` 表 | 轻量级处理 RAG 向量化与备份，**不引入 Redis/Celery** 降低运维复杂度 |
| AI 接入层 | 统一 `LLMProvider` 抽象接口 | 兼容 OpenAI 协议（支持无缝切换本地 Ollama/vLLM 或获批外部 API） |

---

## 2. 工程目录结构规划

```text
ie-system/
├── PROJECT_BRIEF.md
├── ARCHITECTURE.md
├── CONTRACT.md                  # 后续生成：接口与数据库契约
├── HANDOFF.md                   # 后续生成：Agent 交接记录
├── .gitignore                   # 严禁提交真实业务样例、.env、data/、backups/
├── docker-compose.yml
├── deploy/
│   ├── nginx/
│   └── scripts/
│       ├── backup.sh            # 数据库 + 文件定时备份脚本
│       └── reset_admin_pwd.py   # 管理员忘记密码 CLI 重置脚本
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── core/                # 配置、安全哈希、JWT、权限依赖、日志
│   │   ├── db/                  # SQLAlchemy Base、Session、只读 SQL 连接池、Alembic 迁移
│   │   ├── modules/
│   │   │   ├── auth/            # 登录、改密、锁定、管理员重置
│   │   │   ├── users/           # 5人账号、独立权限开关、权限审计
│   │   │   ├── folders/         # 季节_款号校验、标准子目录自动创建
│   │   │   ├── files/           # 上传下载、整数版本、检出锁定、30天回收站
│   │   │   ├── excel/           # 车间表解析器、行匹配、降噪Diff、系统修改记录副本生成
│   │   │   ├── sql_qa/          # 工序入库同步、受控只读 NL2SQL
│   │   │   ├── rag/             # 文档解析、切片、Embedding、版本联动重建、检索
│   │   │   ├── ai_orchestrator/ # 意图路由、SQL+RAG 混合查询、引用组装
│   │   │   └── audit/           # 统一审计日志写入与查询
│   │   └── providers/           # LLM & Embedding 适配器（本地/外部可切换）
│   └── tests/                   # 单元测试、Excel 回归测试、权限穿透测试
└── frontend/
    └── src/                     # App Router 页面与组件
```

---

## 3. 数据库核心模型设计（PostgreSQL + pgvector）

> 所有核心业务表默认包含 `department_id`（一期固定为 `'ie'`），为后续多部门扩展预留隔离能力。

### 3.1 账号、权限与审计
1. **`users`**
   - `id` (UUID, PK), `username` (UNIQUE), `real_name`, `password_hash`, `is_admin` (bool), `must_change_password` (bool), `failed_login_attempts` (int), `locked_until` (timestamptz, nullable), `is_active` (bool), `department_id`, `created_at`, `updated_at`
2. **`user_permissions`**（按账号独立功能开关，1 对 1 关联 `users`）
   - `user_id` (PK/FK), `can_view_file`, `can_download_file`, `can_upload_file`, `can_upload_version`, `can_create_folder`, `can_rename_move`, `can_delete_file`, `can_view_history`, `can_restore_version`, `can_query_ai`（默认全员允许只读 AI 查询）
3. **`permission_change_logs`**
   - `id`, `operator_id`, `target_user_id`, `before_permissions` (jsonb), `after_permissions` (jsonb), `changed_at`
4. **`audit_logs`**（只增不删改）
   - `id`, `user_id`, `action` (如 `LOGIN`, `LOGIN_LOCKED`, `UPLOAD_VERSION`, `CHECKOUT`, `FORCE_UNLOCK`, `SOFT_DELETE`, `PERMANENT_DELETE`, `PASSWORD_RESET`, `NL2SQL_QUERY`), `resource_type`, `resource_id`, `detail` (jsonb), `ip_address`, `created_at`

### 3.2 目录、文件、版本与检出锁定
5. **`folders`**
   - `id` (UUID, PK), `parent_id` (FK, nullable), `name`, `folder_type` (`ROOT` | `STYLE_ROOT` | `SUBFOLDER` | `GENERAL`), `style_code` (如 `SS27_DEMO01`, nullable), `department_id`, `created_by`, `created_at`
6. **`files`**
   - `id` (UUID, PK), `folder_id` (FK), `filename`, `extension`, `current_version_id` (FK, nullable), `current_version_num` (int), `lock_user_id` (FK, nullable), `locked_from_version_id` (FK, nullable), `locked_at` (timestamptz, nullable), `is_deleted` (bool), `deleted_at` (timestamptz, nullable), `deleted_by` (FK, nullable), `purge_after` (timestamptz, nullable), `department_id`, `created_by`, `created_at`
7. **`file_versions`**（不可变历史记录）
   - `id` (UUID, PK), `file_id` (FK), `version_num` (int, 1,2,3...), `based_on_version_id` (FK, nullable), `storage_path` (相对不可变路径), `file_size` (bigint), `sha256_hash` (char(64)), `change_summary` (text, 必填), `selected_sheet_name` (varchar, `.xlsx` 适用), `uploaded_by` (FK), `created_at`

### 3.3 Excel 解析、修改追踪与 SQL 工序表
8. **`excel_diff_batches`**
   - `id` (UUID, PK), `file_id`, `from_version_id` (nullable 首次上传), `to_version_id`, `sheet_name` (如 `车间 (2)`), `workshop_gtm_before`, `workshop_gtm_after`, `total_gtm_before`, `total_gtm_after`, `needs_manual_confirm_count` (int), `parse_status` (`SUCCESS` | `FAILED_MANUAL`), `parse_message`, `created_at`
9. **`excel_diff_items`**
   - `id` (UUID, PK), `batch_id` (FK), `row_index` (int), `op_no` (varchar), `part_name`, `work_type`, `op_name`, `field_name`, `change_type` (`ADD` | `MODIFY` | `DELETE` | `SUSPECT_OP_NO_CHANGE` | `MANUAL_CHECK`), `old_value` (text), `new_value` (text), `reason` (text, 网页端可补充), `is_confirmed` (bool), `updated_by` (FK, nullable), `updated_at`
10. **`style_sheets`**（SQL 查询主表，按最新有效版本同步）
    - `id` (UUID, PK), `file_id` (UNIQUE), `version_id`, `style_folder_code` (如 `SS27_DEMO01`), `customer_style_code` (`D3`), `customer_name` (`F3`), `style_desc` (`I3`), `prod_group` (`A4`), `merchandiser` (`G4`), `workshop_gtm` (`E9`, numeric), `total_gtm` (`I9`, numeric), `sheet_name`, `updated_at`
11. **`style_operations`**（SQL 查询明细表）
    - `id` (UUID, PK), `style_sheet_id` (FK), `row_index` (int), `op_no` (varchar), `part_name`, `work_type`, `op_name`, `val_f` (numeric, nullable), `val_g` (numeric, nullable), `machine` (`I`), `level` (`J`), `std_time` (`K` 计算值, numeric), `sec_time` (`L`, numeric), `score` (`M` 计算值, numeric), `limit_qty` (`N`), `cancel_qty` (`O`), `machine_category` (`P`), `adj_1` (`Q`), `adj_2` (`R`), `adj_3` (`S`), `adj_4` (`T`)

### 3.4 RAG 知识库与后台任务
12. **`rag_documents`**
    - `id` (UUID, PK), `file_id`, `version_id`, `index_status` (`PENDING` | `PROCESSING` | `READY` | `FAILED`), `is_active` (bool, 仅当前最新版本为 true), `chunk_count` (int), `error_message`, `indexed_at`
13. **`rag_chunks`**
    - `id` (UUID, PK), `rag_doc_id` (FK), `file_id`, `version_id`, `version_num` (int), `filename`, `page_number` (int, nullable), `section_title` (varchar, nullable), `chunk_index` (int), `content` (text), `embedding` (`vector(1024)` 或按最终模型维度确定), `is_active` (bool)
    - 索引：`HNSW` 向量索引 + `GIN (gin_trgm_ops)` 文本索引（仅针对 `is_active = true` 建立部分索引，加速检索）。
14. **`async_jobs`**
    - `id` (UUID, PK), `job_type` (`RAG_INDEX` | `BACKUP`), `payload` (jsonb), `status`, `retry_count`, `error_log`, `created_at`, `finished_at`

---

## 4. 核心业务模块详细设计

### 4.1 认证、权限穿透与防爆破
- **会话与认证门禁**：Access Token（短效 JWT，存 HttpOnly Cookie 或内存）+ Refresh Token（`/api/v1/auth/refresh`），密码采用 `Argon2id` 哈希；`users.token_version` 用于在退出、改密、管理员重置或禁用账号时使既有会话立即失效。
- **鉴权执行顺序**：(1) 校验会话与 `token_version`；(2) 校验账号启用且未锁定；(3) 首次改密拦截（`must_change_password: true` 时除改密、退出与 `/api/v1/auth/refresh` 外全部拦截）；(4) 最后判定 `is_admin` 或 `user_permissions.can_*`。
- **防爆破**：连续 5 次密码错误写入 `locked_until = now() + 15min`，并写 `LOGIN_LOCKED` 审计日志。
- **权限穿透原则**：
  - 文件操作前校验对应 `user_permissions.can_*`。
  - **SQL / RAG 查询权限**：查询 `style_sheets`、`style_operations`、`rag_chunks` 前必须校验用户是否拥有 `can_query_ai` 及对应文件的 `can_view_file`（且排除 `is_deleted = true` 回收站文件）。

### 4.2 不可变文件存储与检出锁定流
- **存储路径规范**：`/data/ie-files/{file_id}/{version_id}.bin`，数据库保存真实文件名与扩展名。**原始上传字节流一经落盘永不修改**。
- **检出锁定状态机**：
  - `UNLOCKED` → 用户点击「检出修改」→ `LOCKED(lock_user_id, locked_from_version_id)`。
  - 锁定状态下：**包括检出人与管理员在内的所有用户**均禁止重命名、移动、软删除及恢复历史版本（统一返回 `423 Locked` 并提示当前检出人姓名与检出时间）。
  - 上传新版本时：后端强制校验 `current_user == lock_user_id`，新版本 `based_on_version_id` 自动绑定 `locked_from_version_id`，成功后事务内自动解锁。
  - 检出人可取消检出；管理员可调用「强制解锁」接口解除锁定并写入 `FORCE_UNLOCK` 日志。
- **恢复历史版本**：校验文件处于未锁定状态（锁定返回 `423`），读取目标历史版本的 `storage_path` 与 `sha256_hash`，创建一条新的 `file_versions` 记录（`version_num = current + 1`，`change_summary = "由 V{n} 恢复"`），若目标版本有 `selected_sheet_name` 则沿用该表名重新触发一次 Diff 与 SQL 同步。

### 4.3 Excel `车间` 表解析与 Diff 引擎（M2 核心）

```text
上传 .xlsx ──▶ 预检接口扫描所有含「车间」的工作表名（排除「系统修改记录」与「车间初稿」）
                  │
                  ▼ (前端默认预选最高编号「车间 (n)」或「车间」；若无候选表，允许作为普通 .xlsx 保存)
             解析正式工作表（按固定列位 A..T，Row 3/4 元数据，Row 12 表头，Row 13+ 数据）
                  │
                  ├──▶ 校验 D3 客户款号与父目录「季节_款号」是否一致（不一致返回警告）
                  │
                  ├──▶ 过滤所有匹配 /^备用工序\d+$/ 的空槽位行
                  │
                  ▼ (若存在上一版本，执行三阶段行匹配)
             1. 同工序号（非空且唯一）与 `^备用工序\d+$` 槽位转换优先生成 ADD/DELETE
             2. 其余唯一非空工序号精确匹配（重复或空工序号不跨行强行关联）
             3. 仍未匹配行按「部位(B) + 工种(C) + 工序名称(D)」1对1高相似匹配 → 标记「疑似工序号变更，请人工确认」
                  │
                  ▼ (字段比对与降噪)
             - 仅对比人填字段（B,C,D,F,G,I,J,L,N,O,P,Q,R,S,T）及真实公式文本变化
             - 过滤 <shared si=...> XML 序列化差异
             - K(标准工时)/M(积分) 仅在批次汇总记录「总GTM」变化，不逐行刷屏
                  │
                  ▼
             写入 excel_diff_batches + excel_diff_items + 同步更新 style_sheets / style_operations
```

- **带「系统修改记录」工作表副本的生成策略**：
  - **按需生成/下载导出**（不篡改原始存储文件）：当用户点击「下载含修改记录副本」时，后端基于该版本的原始 `.xlsx` 文件，使用 `openpyxl` 仅追加/更新名为 `系统修改记录` 的工作表，并将其 `sheet_state = 'hidden'`（默认隐藏，防止车间误打印），其余所有工作表的行结构、公式、样式与隐藏列**零改动**。
  - **异常保护**：若上传解析失败，捕获异常并标记 `parse_status = FAILED_MANUAL`，原始文件照常保存且保留旧版 `style_sheets` 数据不变；若按需下载副本保存失败，返回 `500` 明确提示并确保原始文件不受影响。

### 4.4 受控只读 NL2SQL（M3 核心）
为杜绝 AI 幻觉与越权 SQL 执行，NL2SQL 采用 **「Schema 注入 + 只读账号 + AST 安全网关 + 溯源包装」** 四层防护：
1. **独立只读数据库账号与受控视图**：FastAPI 专门维护一个连接池使用 PostgreSQL 只读角色 `ie_readonly`，仅授予受控只读视图 `v_active_style_sheets` 与 `v_active_style_operations`（自动过滤回收站文件并落实列白名单）的 `SELECT` 权限，从数据库底层物理阻断任何写操作与系统表/敏感列访问。
2. **受控 Schema 上下文**：仅向 LLM 暴露受控只读视图 `v_active_style_sheets` 与 `v_active_style_operations` 的脱敏结构、字段中文业务含义及示例查询，不暴露底表名。
3. **SQL 安全网关（`sqlglot` 解析校验）**：
   - 仅允许单条 `SELECT` 语句。
   - 校验 AST 中引用的表名必须在白名单内（禁止访问 `users`、`audit_logs` 等系统表）。
   - 自动附加 `LIMIT 200` 上限与 `SET LOCAL statement_timeout = '5000ms'`。
4. **结果溯源与拒答**：返回数据时必须附带涉及的 `style_folder_code` 与 `version_num`；若问题超出表结构范围或 SQL 校验失败，直接向用户说明无法查询，严禁编造数据。

### 4.5 RAG 知识检索与 SQL+RAG 混合编排（M3 核心）
- **文档切片策略**：
  - PDF 按页提取文本，保留 `page_number`；Word 按标题层级提取，保留 `section_title`。
  - 切片大小建议 500–800 字符，重叠 100 字符；每个 Chunk 强制携带 `filename`、`version_num`、`page_number`。
- **版本联动切换**：文件上传新版本时先保持旧版本 `is_active = true` 可查；待新版本解析与向量化完成后，在事务内加行锁校验 `files.current_version_id` 后原子将旧版本置 `false`、新版本置 `true`（未就绪或失败期间通过 `index_warnings` 提示）。
- **混合检索（Hybrid Search）**：结合 `pgvector` 余弦相似度与 `pg_trgm` 关键词匹配，按 RRF（Reciprocal Rank Fusion）重排后取 Top-K（如 K=6）。
- **SQL + RAG 混合查询流程**：
  1. **问题路由**：AI 编排器判断问题属于 `SQL_ONLY`、`RAG_ONLY` 还是 `HYBRID`。
  2. **并行取证**：`HYBRID` 模式下分别执行受控 NL2SQL 与 RAG 混合检索。
  3. **严格引用生成**：将 SQL 返回的结构化表格与 RAG 检索到的原文片段（含文件名、版本号、页码）一并交给 LLM 组织回答，System Prompt 强制要求每条结论标注来源且不得脑补未检索到的工艺参数。

---

## 5. AI 模型抽象与安全合规设计

- 定义统一接口 `BaseLLMProvider`（`chat_completion`、`embed_texts`），业务层不直接耦合特定厂商 SDK。
- 支持两种部署模式通过环境变量一键切换：
  1. **内网本地模式（推荐优先验证）**：对接公司内网部署的 Ollama / vLLM（如 Qwen2.5 + BGE-M3），企业数据不出内网。
  2. **外部 API 模式（需审批后启用）**：对接获批的外部大模型 API；**审批覆盖原始文档及工序 SQL 结果、RAG 检索片段、Embedding 输入等全部派生内容，开发阶段严禁将用户提供的 4 份未脱敏 `.xlsx` 样例及其派生内容发送至任何外部 API**。

---

## 6. 数据备份与运维设计

- **独立存储卷**：`/data/ie-files`（正式文件）与 `/data/ie-backups`（备份）物理/逻辑隔离。
- **每日定时备份（`backup.sh`）**：
  - 按同一 `batch_id` 生成一致性快照目录 `/data/ie-backups/{batch_id}/`：
  - 基于 PostgreSQL 同一导出事务快照（`pg_export_snapshot` / `--snapshot`）导出 `db.dump` 并同时记录文件保护清单（含有效文件与 30 天内可恢复回收站文件），标记 `backup_records.status = 'RUNNING'`；
  - 拷贝完成并校验保护清单内文件存在与 SHA-256 一致前，暂缓对清单内文件的物理删除；校验通过后标记为 `READY_FOR_RESTORE`（保留天数按 TBD 确认后配置，默认建议保留最近 30 天）。
- **回收站自动清理**：每日定时任务扫描 `files.is_deleted = true AND purge_after < now()`，在避开 `RUNNING` 备份保护清单的前提下物理清理过期文件及关联版本/索引并记入审计日志。

---

## 7. 关键技术风险与 Codex 重点审查清单

在后续生成 `CONTRACT.md` 与进入编码前，以下 4 点需由 Codex 重点审查验证：

1. **复杂 `.xlsx` 写入 `系统修改记录` 的兼容性**：
   - 使用 `openpyxl` 加载含大量合并单元格、条件格式、隐藏列与共享公式的真实样例后保存，是否会导致原表公式失效或样式丢失？需在 M0/M2 前用本地 4 份样例做无损保存测试。
2. **共享公式 XML 噪音过滤精度**：
   - 需验证仅靠 `openpyxl` 读取公式字符串是否足以完全屏蔽 `<shared si=...>` 差异，还是需要在解析层补充标准化公式对比逻辑。
3. **NL2SQL 边界安全**：
   - 确认 `sqlglot` AST 白名单规则与 PostgreSQL `ie_readonly` 角色权限配置无绕过漏洞。
4. **2 个月工期下的轻量队列可靠性**：
   - 确认 PostgreSQL `async_jobs` 轮询 Worker 在容器重启后的断点恢复机制（如将卡在 `PROCESSING` 超过 10 分钟的任务自动重置为 `PENDING`）。
