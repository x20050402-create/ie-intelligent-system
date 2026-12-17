# IE 智能系统技术契约（CONTRACT.md）

**文档版本：** V1.5（已同步修复快照事务生命周期与 RAG 向量迁移归属）  
**文档状态：** 已正式冻结（2026-12-12，`IE-001` 实测通过并经用户批准冻结）  
**上游依据：** [PROJECT_BRIEF.md](file:///mnt/d/projects/ie-system/PROJECT_BRIEF.md)、[ARCHITECTURE.md](file:///mnt/d/projects/ie-system/ARCHITECTURE.md)  
**契约原则：** 前后端、数据库迁移及 AI 模块开发必须严格遵守本契约；任何核心表结构、权限键、版本状态机或 API 路径变更，必须先更新本文件并同步通知相关 Agent。

---

## 1. 安全、合规与仓库红线契约

1. **禁止提交敏感文件**：`.gitignore` 必须包含并拦截以下路径：
   - `*.xlsx`、`*.xls`、`*.pdf`、`*.docx`（测试用真实/脱敏业务文件）
   - `data/`、`backups/`、`.env`、`.env.*`（仅允许提交 `.env.example`）
2. **样例数据隔离**：用户提供的 4 份未脱敏 `.xlsx` 样例仅限本地测试读取，**禁止写入 Git**、**禁止在日志中打印完整工序明细**、**禁止发送至任何外部大模型 API**。
3. **部署与外部模型审批红线**：
   - 个人电脑仅作本地开发与模拟测试；真实 5 人试点**必须部署在公司批准的内网服务器或虚拟机上**。
   - 正式启用外部大模型 API 前**必须先获得公司审批确认**；审批覆盖范围包括原始文档以及**工序 SQL 查询结果、RAG 检索片段、Embedding 输入文本**等一切派生内容。未获批前仅允许接入内网本地模型或离线测试桩。
4. **密码与密钥**：用户密码必须使用 `Argon2id` 哈希存储；JWT 密钥与数据库密码必须通过环境变量注入，禁止硬编码。

---

## 2. 数据库表结构契约（PostgreSQL 16 + pgvector）

> 扩展要求：`CREATE EXTENSION IF NOT EXISTS "pgcrypto";`、`CREATE EXTENSION IF NOT EXISTS "vector";`、`CREATE EXTENSION IF NOT EXISTS "pg_trgm";`。  
> 所有时间字段统一使用 `TIMESTAMPTZ`（UTC 存储，前端按 `Asia/Shanghai` 展示）。

### 2.1 账号、权限与审计
- **`users`**
  - `id` `UUID PK DEFAULT gen_random_uuid()`
  - `username` `VARCHAR(64) UNIQUE NOT NULL`
  - `real_name` `VARCHAR(64) NOT NULL`
  - `password_hash` `TEXT NOT NULL`
  - `is_admin` `BOOLEAN NOT NULL DEFAULT FALSE`
  - `must_change_password` `BOOLEAN NOT NULL DEFAULT TRUE`
  - `failed_login_attempts` `INTEGER NOT NULL DEFAULT 0`
  - `locked_until` `TIMESTAMPTZ NULL`
  - `is_active` `BOOLEAN NOT NULL DEFAULT TRUE`
  - `token_version` `INTEGER NOT NULL DEFAULT 1`（退出、改密、管理员重置密码或禁用账号时原子递增，使既有 Access 与 Refresh Token 立即失效）
  - `department_id` `VARCHAR(32) NOT NULL DEFAULT 'ie'`
  - `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`
  - `updated_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`user_permissions`**（严格 1:1 绑定 `users.id`，用于非管理员成员的动态权限控制）
  - `user_id` `UUID PK REFERENCES users(id) ON DELETE CASCADE`
  - `can_view_file` `BOOLEAN NOT NULL DEFAULT TRUE`
  - `can_download_file` `BOOLEAN NOT NULL DEFAULT TRUE`
  - `can_upload_file` `BOOLEAN NOT NULL DEFAULT FALSE`
  - `can_upload_version` `BOOLEAN NOT NULL DEFAULT FALSE`
  - `can_create_folder` `BOOLEAN NOT NULL DEFAULT FALSE`
  - `can_rename_move` `BOOLEAN NOT NULL DEFAULT FALSE`
  - `can_delete_file` `BOOLEAN NOT NULL DEFAULT FALSE`
  - `can_view_history` `BOOLEAN NOT NULL DEFAULT TRUE`
  - `can_restore_version` `BOOLEAN NOT NULL DEFAULT FALSE`
  - `can_query_ai` `BOOLEAN NOT NULL DEFAULT TRUE`
  - **认证与鉴权执行顺序（严格不可跳过）**：
    1. 校验 Token 签名、有效期及 `token_version == users.token_version`（失败返回 `401`）。
    2. 校验 `users.is_active = TRUE` 且未处于锁定状态（禁用或锁定返回 `403`）。
    3. 校验 `must_change_password = FALSE`：若为 `TRUE`，除 `POST /api/v1/auth/change-password`、`POST /api/v1/auth/logout` 及 `POST /api/v1/auth/refresh` 外，**一律拦截并返回 `403`（含管理员）**。
    4. 最后判定业务权限：当 `users.is_admin = TRUE` 时，放行全部文件、目录、版本、回收站、AI 查询及管理操作；当 `users.is_admin = FALSE` 时，严格按 `user_permissions` 实时校验（修改后立即生效于后续每次请求）。

- **`permission_change_logs`**
  - `id` `UUID PK`, `operator_id` `UUID FK`, `target_user_id` `UUID FK`, `before_permissions` `JSONB NOT NULL`, `after_permissions` `JSONB NOT NULL`, `changed_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`audit_logs`**（应用层只提供 `INSERT` 与 `SELECT`，禁止 `UPDATE`/`DELETE`）
  - `id` `UUID PK`, `user_id` `UUID NULL`, `action` `VARCHAR(64) NOT NULL`, `resource_type` `VARCHAR(32) NULL`, `resource_id` `UUID NULL`, `detail` `JSONB NOT NULL DEFAULT '{}'::jsonb`, `ip_address` `VARCHAR(64) NULL`, `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`
  - 索引：`INDEX idx_audit_created_at ON audit_logs (created_at DESC)`、`INDEX idx_audit_action ON audit_logs (action)`

### 2.2 目录、文件、版本与检出锁
- **`folders`**
  - `id` `UUID PK`, `parent_id` `UUID NULL REFERENCES folders(id)`, `name` `VARCHAR(128) NOT NULL`, `folder_type` `VARCHAR(24) NOT NULL`（枚举：`ROOT` | `STYLE_ROOT` | `SUBFOLDER` | `GENERAL`）, `style_code` `VARCHAR(64) NULL`, `department_id` `VARCHAR(32) NOT NULL DEFAULT 'ie'`, `created_by` `UUID FK`, `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`
  - 唯一约束：`UNIQUE (parent_id, name)`

- **`files`**
  - `id` `UUID PK`, `folder_id` `UUID NOT NULL REFERENCES folders(id)`, `filename` `VARCHAR(255) NOT NULL`, `extension` `VARCHAR(32) NOT NULL`, `current_version_id` `UUID NULL`, `current_version_num` `INTEGER NOT NULL DEFAULT 0`, `lock_user_id` `UUID NULL REFERENCES users(id)`, `locked_from_version_id` `UUID NULL`, `locked_at` `TIMESTAMPTZ NULL`, `is_deleted` `BOOLEAN NOT NULL DEFAULT FALSE`, `deleted_at` `TIMESTAMPTZ NULL`, `deleted_by` `UUID NULL`, `purge_after` `TIMESTAMPTZ NULL`, `department_id` `VARCHAR(32) NOT NULL DEFAULT 'ie'`, `created_by` `UUID FK`, `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`
  - 部分唯一约束：`CREATE UNIQUE INDEX uq_files_folder_name_active ON files (folder_id, filename) WHERE is_deleted = FALSE;`

- **`file_versions`**（不可变历史记录）
  - `id` `UUID PK`, `file_id` `UUID NOT NULL REFERENCES files(id) ON DELETE CASCADE`, `version_num` `INTEGER NOT NULL`, `based_on_version_id` `UUID NULL`, `storage_path` `TEXT NOT NULL`, `file_size` `BIGINT NOT NULL`, `sha256_hash` `CHAR(64) NOT NULL`, `change_summary` `TEXT NOT NULL`, `selected_sheet_name` `VARCHAR(128) NULL`（普通文件或无候选普通 `.xlsx` 为 `NULL`）, `uploaded_by` `UUID NOT NULL REFERENCES users(id)`, `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`
  - 唯一约束：`UNIQUE (file_id, version_num)`

### 2.3 Excel 修改追踪与 SQL 工序表
- **`excel_diff_batches`**
  - `id` `UUID PK`, `file_id` `UUID FK`, `from_version_id` `UUID NULL`, `to_version_id` `UUID NOT NULL`, `sheet_name` `VARCHAR(128) NOT NULL`, `workshop_gtm_before` `NUMERIC(12,4) NULL`, `workshop_gtm_after` `NUMERIC(12,4) NULL`, `total_gtm_before` `NUMERIC(12,4) NULL`, `total_gtm_after` `NUMERIC(12,4) NULL`, `needs_manual_confirm_count` `INTEGER NOT NULL DEFAULT 0`, `parse_status` `VARCHAR(24) NOT NULL`（`SUCCESS` | `FAILED_MANUAL`）, `parse_message` `TEXT NULL`, `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`excel_diff_items`**
  - `id` `UUID PK`, `batch_id` `UUID NOT NULL REFERENCES excel_diff_batches(id) ON DELETE CASCADE`, `row_index` `INTEGER NOT NULL`, `op_no` `VARCHAR(32) NULL`, `part_name` `VARCHAR(128) NULL`, `work_type` `VARCHAR(64) NULL`, `op_name` `TEXT NULL`, `field_name` `VARCHAR(64) NOT NULL`, `change_type` `VARCHAR(32) NOT NULL`（`ADD` | `MODIFY` | `DELETE` | `SUSPECT_OP_NO_CHANGE` | `MANUAL_CHECK`）, `old_value` `TEXT NULL`, `new_value` `TEXT NULL`, `reason` `TEXT NULL`, `is_confirmed` `BOOLEAN NOT NULL DEFAULT TRUE`, `updated_by` `UUID NULL`, `updated_at` `TIMESTAMPTZ NULL`

- **`style_sheets`**（SQL 查询主表，每份有效工序 `.xlsx` 文件仅保留最近一次**解析成功**的记录）
  - `id` `UUID PK`, `file_id` `UUID UNIQUE NOT NULL REFERENCES files(id) ON DELETE CASCADE`, `version_id` `UUID NOT NULL`, `version_num` `INTEGER NOT NULL`, `style_folder_code` `VARCHAR(64) NOT NULL`, `customer_style_code` `VARCHAR(64) NULL`, `customer_name` `VARCHAR(128) NULL`, `style_desc` `VARCHAR(255) NULL`, `prod_group` `VARCHAR(128) NULL`, `merchandiser` `VARCHAR(64) NULL`, `workshop_gtm` `NUMERIC(12,4) NULL`, `total_gtm` `NUMERIC(12,4) NULL`, `sheet_name` `VARCHAR(128) NOT NULL`, `department_id` `VARCHAR(32) NOT NULL DEFAULT 'ie'`, `updated_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`

- **`style_operations`**（SQL 查询明细表）
  - `id` `UUID PK`, `style_sheet_id` `UUID NOT NULL REFERENCES style_sheets(id) ON DELETE CASCADE`, `row_index` `INTEGER NOT NULL`, `op_no` `VARCHAR(32) NULL`, `part_name` `VARCHAR(128) NULL`, `work_type` `VARCHAR(64) NULL`, `op_name` `TEXT NULL`, `val_f` `NUMERIC(12,4) NULL`, `val_g` `NUMERIC(12,4) NULL`, `machine` `VARCHAR(128) NULL`, `level` `VARCHAR(32) NULL`, `std_time` `NUMERIC(12,4) NULL`, `sec_time` `NUMERIC(12,4) NULL`, `score` `NUMERIC(12,4) NULL`, `limit_qty` `VARCHAR(64) NULL`, `cancel_qty` `VARCHAR(64) NULL`, `machine_category` `VARCHAR(64) NULL`, `adj_1` `VARCHAR(64) NULL`, `adj_2` `VARCHAR(64) NULL`, `adj_3` `VARCHAR(64) NULL`, `adj_4` `VARCHAR(64) NULL`

### 2.4 RAG 向量库、异步任务与批次备份
- **`rag_documents`**
  - `id` `UUID PK`, `file_id` `UUID NOT NULL`, `version_id` `UUID UNIQUE NOT NULL`（防止同版本重复写入）, `index_status` `VARCHAR(24) NOT NULL`（`PENDING` | `PROCESSING` | `READY` | `FAILED`）, `is_active` `BOOLEAN NOT NULL DEFAULT FALSE`, `chunk_count` `INTEGER NOT NULL DEFAULT 0`, `error_message` `TEXT NULL`, `indexed_at` `TIMESTAMPTZ NULL`

- **`rag_chunks`**（**M3 `Task-09` 在 `EMBEDDING_DIM` 选型锁定后执行建表与索引迁移**）
  - `id` `UUID PK`, `rag_doc_id` `UUID NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE`, `file_id` `UUID NOT NULL`, `version_id` `UUID NOT NULL`, `version_num` `INTEGER NOT NULL`, `filename` `VARCHAR(255) NOT NULL`, `page_number` `INTEGER NULL`, `section_title` `VARCHAR(255) NULL`, `chunk_index` `INTEGER NOT NULL`, `content` `TEXT NOT NULL`, `embedding` `vector(<EMBEDDING_DIM>)`（维度由确认后的配置 `EMBEDDING_DIM` 锁定）, `is_active` `BOOLEAN NOT NULL DEFAULT FALSE`, `department_id` `VARCHAR(32) NOT NULL DEFAULT 'ie'`
  - 索引：`CREATE INDEX idx_rag_chunks_active_vec ON rag_chunks USING hnsw (embedding vector_cosine_ops) WHERE is_active = TRUE;`、`CREATE INDEX idx_rag_chunks_active_trgm ON rag_chunks USING gin (content gin_trgm_ops) WHERE is_active = TRUE;`

- **`async_jobs`**（轻量可靠任务队列与防并发栅栏契约）
  - `id` `UUID PK`, `job_type` `VARCHAR(32) NOT NULL`（`RAG_INDEX` | `BACKUP` | `RECYCLE_PURGE`）, `idempotency_key` `VARCHAR(128) UNIQUE NOT NULL`（如 `RAG_INDEX:{version_id}`）, `claim_token` `UUID NULL`, `payload` `JSONB NOT NULL`, `status` `VARCHAR(24) NOT NULL DEFAULT 'PENDING'`（`PENDING` | `PROCESSING` | `DONE` | `FAILED`）, `retry_count` `INTEGER NOT NULL DEFAULT 0`, `max_retries` `INTEGER NOT NULL DEFAULT 3`, `error_log` `TEXT NULL`, `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`, `started_at` `TIMESTAMPTZ NULL`, `finished_at` `TIMESTAMPTZ NULL`
  - **执行与栅栏恢复规则**：
    1. Worker 使用 `SELECT ... FOR UPDATE SKIP LOCKED` 领取任务，同时生成全新 `claim_token = gen_random_uuid()` 并置 `status = 'PROCESSING'`、`started_at = now()`。
    2. 容器重启恢复及定时巡检：若任务处于 `PROCESSING` 超过 10 分钟，且 `retry_count < max_retries`，重置 `status = 'PENDING'`、`claim_token = NULL` 并递增 `retry_count`；达到上限则置 `FAILED`。
    3. **防并发写入、文件串行与防乱序激活**：Worker 写入切片并准备提交终态时，必须执行带栅栏条件的原子更新：`WHERE id = :job_id AND claim_token = :claim_token AND status = 'PROCESSING'`（受影响行数为 0 则立即回滚）；针对 `RAG_INDEX` 激活切换，须先在事务内对 `files` 对应行执行 `SELECT ... FOR UPDATE` 与同文件版本发布串行化，再校验 `rag_documents.version_id == files.current_version_id AND files.is_deleted = FALSE`，校验通过后才将旧版本 `is_active` 置 `FALSE`、当前新版本置 `TRUE`（新版本未就绪或失败期间，旧版本索引保持可用）。`BACKUP` 使用独立 `batch_id` 目录（重试使用新 `batch_id` 或清理自身 `RUNNING` 目录），`RECYCLE_PURGE` 遵循幂等删除与备份保护清单约束。

- **`backup_records`**（同批次数据库与文件快照关联记录）
  - `id` `UUID PK`, `batch_id` `VARCHAR(64) UNIQUE NOT NULL`（如 `20270115T020000Z`）, `snapshot_ts` `TIMESTAMPTZ NOT NULL`, `backup_type` `VARCHAR(24) NOT NULL`, `status` `VARCHAR(24) NOT NULL`（`PREPARING` | `RUNNING` | `READY_FOR_RESTORE` | `FAILED`）, `protection_manifest` `JSONB NOT NULL DEFAULT '[]'::jsonb`（同快照导出的 `file_id` / `storage_path` 保护清单）, `db_backup_path` `TEXT NULL`, `files_backup_path` `TEXT NULL`, `size_bytes` `BIGINT NULL`, `error_message` `TEXT NULL`, `created_at` `TIMESTAMPTZ NOT NULL DEFAULT now()`

### 2.5 受控只读视图与数据库角色契约（M3）
- 禁止将底层业务表直接授予 `ie_readonly`，必须通过受控只读视图落实**列白名单**、**最近有效解析版本对齐**与**非删除过滤**（一期固定 `department_id = 'ie'`）：
  - **`v_active_style_sheets`**：`JOIN files f ON s.file_id = f.id WHERE f.is_deleted = FALSE AND s.department_id = 'ie'`（注：`style_sheets` 仅在 `.xlsx` 解析成功时更新，新版本解析失败时不覆盖旧记录，因此 `s.version_id` 始终代表该文件最新**有效可查询**版本；`index_warnings` 会同时提示存在解析失败的新版本），暴露列：`style_sheet_id`, `file_id`, `version_id`, `filename`, `version_num`, `style_folder_code`, `customer_style_code`, `customer_name`, `style_desc`, `prod_group`, `merchandiser`, `workshop_gtm`, `total_gtm`, `sheet_name`, `updated_at`。
  - **`v_active_style_operations`**：`JOIN v_active_style_sheets v ON o.style_sheet_id = v.style_sheet_id`，暴露列：`style_sheet_id`, `file_id`, `version_id`, `style_folder_code`, `filename`, `version_num`, `row_index`, `op_no`, `part_name`, `work_type`, `op_name`, `val_f`, `val_g`, `machine`, `level`, `std_time`, `sec_time`, `score`, `limit_qty`, `cancel_qty`, `machine_category`, `adj_1`, `adj_2`, `adj_3`, `adj_4`。
- 权限初始化：
  - `REVOKE ALL ON ALL TABLES IN SCHEMA public FROM ie_readonly;`
  - `GRANT SELECT ON v_active_style_sheets, v_active_style_operations TO ie_readonly;`

---

## 3. REST API 接口与权限契约（前缀 `/api/v1`）

### 3.1 通用规范
- 响应格式：成功返回 JSON（或文件流），错误返回 `{"code": "ERROR_CODE", "message": "人类可读中文提示", "detail": ...}`。
- **单文件上传大小上限统一为 50 MB（`52,428,800` 字节）**，同时适用于首次上传与发布新版本，超限返回 `413 Payload Too Large`。
- 关键状态码：
  - `401 Unauthorized`：未登录、Token 过期或 `token_version` 已失效。
  - `403 Forbidden`：权限开关未授权、非管理员操作、账号禁用/锁定或 `must_change_password=true` 未改密。
  - `404 Not Found`：资源不存在，或通过直达文件接口访问已移入回收站（`is_deleted = TRUE`）的文件。
  - `409 Conflict`：同名文件/目录冲突（如回收站恢复时原目录已存在同名有效文件）。
  - `423 Locked`：文件已被检出锁定（返回 `lock_user_name`、`locked_at`）。

### 3.2 认证、账号与管理员重置
- `POST /api/v1/auth/login`（公开）：校验账号密码、防爆破（5 次锁 15 分钟），返回 Access/Refresh Token、用户与实时权限及 `must_change_password`。
- `GET /api/v1/auth/me`（已登录，允许 `must_change_password=true` 调用）：返回当前登录用户最新账号状态与实时 `user_permissions` 权限开关，供前端刷新同步。
- `POST /api/v1/auth/refresh`（持有有效 Refresh Token）：严格校验 `token_version == users.token_version`、`is_active = TRUE` 与未处于 `locked_until` 锁定期（不拦截 `must_change_password = TRUE`，以便用户在改密前保持刷新能力）后签发新 Access Token；失效/禁用/锁定返回 `401`/`403`。
- `POST /api/v1/auth/change-password`（已登录，允许 `must_change_password=true` 调用）：修改密码并原子递增 `token_version`（使旧 Access/Refresh Token 全部失效，需重新登录或返回新 Token）。
- `POST /api/v1/auth/logout`（已登录，允许 `must_change_password=true` 调用）：原子递增 `token_version` 使既有会话失效并写审计日志。
- `GET /api/v1/users` / `POST /api/v1/users`（**仅管理员 `is_admin`**）：查看 5 人账号列表、创建账号（生成临时密码，`must_change_password = TRUE`）。
- `PATCH /api/v1/users/{user_id}/permissions`（**仅管理员 `is_admin`**）：动态修改 10 个 `can_*` 权限开关并写入 `permission_change_logs`。
- `POST /api/v1/users/{user_id}/reset-password`（**仅管理员 `is_admin`**）：重置成员密码为临时密码、`must_change_password = TRUE`、原子递增 `token_version` 使该成员既有 Access/Refresh Token 立即失效，并记入 `audit_logs`。
- **管理员 CLI 重置契约**：`deploy/scripts/reset_admin_pwd.py --username <admin_user>`（重置密码并递增 `token_version`，写入 `PASSWORD_RESET` 审计日志），纳入 M1 验收。

### 3.3 目录、文件、版本、检出锁与回收站
- `GET /api/v1/folders/tree`（需 `can_view_file`）：获取目录树（含 `通用IE资料` 与所有款号目录）。
- `POST /api/v1/folders/styles`（需 `can_create_folder`）：专用「新建款号」接口，允许合法中英文/数字/空格/连字符款号名（1–64 字符，示例 `SS27 DEMO-01`、`BRAND-A S5 001`、`秋冬 2026翻单-1`，禁止路径非法字符与 `.`/`..`），自动生成 `工序表/`、`工艺单/`、`其他资料/`。
- `POST /api/v1/folders`（需 `can_create_folder`）：在通用目录或款号子目录下创建子文件夹，禁止直接在根目录创建普通文件夹。
- `PATCH /api/v1/folders/{folder_id}`（需 `can_rename_move`）：重命名款号目录或自定义子目录（禁止修改内置 `ROOT`/`GENERAL` 根目录；重命名款号目录时同步更新其下属目录的 `style_code` 并写审计日志）。
- `DELETE /api/v1/folders/{folder_id}`（需 `can_delete_file`）：删除款号目录或自定义子目录（禁止删除内置 `ROOT`/`GENERAL` 根目录；允许直接连同下属子目录与文件一并彻底删除，若存在已检出锁定文件返回 `423`、命中备份保护窗口返回 `409`，写审计日志）。
- `GET /api/v1/files`（需 `can_view_file`）：按 `folder_id` 列出有效文件（`is_deleted = FALSE`），支持 `q`（文件名/款号搜索）。
- `POST /api/v1/files/upload`（需 `can_upload_file`，限制 `<= 50MB`）：首次上传新文件（`V1`）。`.xlsx` 选表规则见 §4.1。
- `POST /api/v1/files/{file_id}/checkout`（需 `can_upload_version`）：检出锁定文件。**检出锁定永不自动超时过期**。
- `POST /api/v1/files/{file_id}/cancel-checkout`（当前检出人）：取消锁定。
- `POST /api/v1/files/{file_id}/force-unlock`（**仅管理员 `is_admin`**）：强制解锁并记录原因。
- `POST /api/v1/files/{file_id}/versions`（需 `can_upload_version` + 当前用户为检出人，限制 `<= 50MB`）：上传新版本（必填 `change_summary`；`.xlsx` 选表规则见 §4.1），自动解锁并递增版本号。
- **统一版本发布提交顺序与孤立文件回收（同时适用于首传 `V1`、新版本 `V2+` 与历史恢复 `restore`）**：
  1. （首传/新版本）计算 SHA-256 并写入不可变文件 `/data/ie-files/{file_id}/{version_id}.bin`（`restore` 复用目标版本的 `storage_path` 与 `sha256_hash`，不写入新 `.bin`）；
  2. 单事务写入 `file_versions`、更新 `files.current_version_id/num`、解锁、写入 `excel_diff_*`；若 `.xlsx` 选定正式表且解析成功则更新 `style_sheets/operations`，若 `.xlsx` 为零候选普通保存（`selected_sheet_name IS NULL`）则删除旧 `style_sheets` 记录避免残留旧工序被查出，若解析失败记 `FAILED_MANUAL` 且**保留旧版 `style_sheets` 不变**；写入 `audit_logs`；若为 PDF/Word 则创建新 `rag_documents(PENDING)` 与 `async_jobs(RAG_INDEX)`（**保持旧版 `is_active` 不变直至新任务就绪**）；
  3. 若事务异常回滚：首传/新版本立即删除本次 `.bin`，`restore` 回滚**严禁删除复用的历史 `.bin`**；若进程在落盘后、提交前崩溃，由启动巡检与每日 GC 清理**修改时间超过 24 小时**、未被任何 `file_versions.storage_path` 引用且不在 `RUNNING` 备份保护清单内的孤立 `.bin` 文件。
- `GET /api/v1/files/{file_id}/versions`（需 `can_view_history`）：查看全部历史版本（回收站文件返回 `404`）。
- `GET /api/v1/files/{file_id}/versions/{version_id}/download`（需 `can_download_file`）：下载原始不可变文件（回收站文件返回 `404`）。
- `POST /api/v1/files/{file_id}/versions/{version_id}/restore`（需 `can_restore_version`）：恢复指定历史版本并生成新版本。**若文件处于检出锁定状态，对包括检出人与管理员在内的所有人均返回 `423 Locked` 阻止恢复**。若目标历史版本存在 `selected_sheet_name`，则沿用该表名重新执行一次 Diff 与 SQL 同步；若目标版本为 `.xlsx` 且 `selected_sheet_name IS NULL`，仅当工作簿本身零候选表时允许按普通文件恢复，若其含合法候选表（如 M1 阶段存入的历史版本）则须在请求中提供合法 `selected_sheet_name` 否则返回 `400`。
- `PATCH /api/v1/files/{file_id}`（需 `can_rename_move`，**已锁定返回 `423 Locked`**，锁对检出人与管理员均生效）：重命名或移动文件。
- `DELETE /api/v1/files/{file_id}`（需 `can_delete_file`，**已锁定返回 `423 Locked`**，锁对检出人与管理员均生效）：软删除移入回收站（`purge_after = now() + 30 days`）。
- `GET /api/v1/recycle-bin`（需 `can_delete_file` 或 `is_admin`）：列出 30 天内可恢复的已删除文件。
- `POST /api/v1/recycle-bin/{file_id}/restore`（需 `can_delete_file` 或 `is_admin`）：仅当 `now() <= purge_after` 时允许恢复；若原目录已存在同名有效文件返回 `409 Conflict`。
- `DELETE /api/v1/recycle-bin/{file_id}/permanent`（**仅管理员 `is_admin`**）：请求体必须携带 `{"confirm": true}` 完成二次确认；事务内清理关联数据库记录、物理删除 `/data/ie-files/{file_id}/` 目录并写入 `PERMANENT_DELETE` 审计日志（30 天到期自动清理执行同等物理清理并写入 `AUTO_PURGE` 日志；若当前存在 `RUNNING` 备份任务且清单包含该 `file_id`，物理删除延后至备份快照完成后执行）。

### 3.4 Excel 预检、Diff 追踪与副本导出
- `POST /api/v1/excel/precheck`（需 `can_upload_file` 或 `can_upload_version`）：临时扫描 `.xlsx` 工作表，返回候选正式表（仅含「车间」且**排除 `系统修改记录` 与 `车间初稿`**）及推荐默认表名（按编号数值大小取最高 `车间 (n)`，无括号版本则取 `车间`），同时返回 `D3` 客户款号与所属款号目录是否一致的提醒；若无候选表，返回 `has_candidates: false` 供前端提示按普通 `.xlsx` 保存。
- `GET /api/v1/files/{file_id}/versions/{version_id}/diff`（需 `can_view_file` 与 `can_view_history`，回收站文件返回 `404`）：获取该版本对应的 `excel_diff_batches`（含 `workshop_gtm_before/after` 与 `total_gtm_before/after`）与 `excel_diff_items`。
- `PATCH /api/v1/excel/diff-items/{item_id}`（需 `can_upload_version`）：支持 `reason` 补充及针对 `SUSPECT_OP_NO_CHANGE` 的 `action: "CONFIRM" | "REJECT"`（确认关联或驳回为独立新增/删除）。
- `GET /api/v1/files/{file_id}/versions/{version_id}/export-with-changelog`（需 `can_download_file`，回收站文件返回 `404`）：基于原始 `.xlsx` 动态生成并下载含默认隐藏 `系统修改记录` 工作表的副本；若副本保存阶段异常，返回 `500` 明确提示并确保原始文件不受任何影响。

### 3.5 AI 智能查询（NL2SQL + RAG + 混合）与审计
- `POST /api/v1/ai/query`（**同时校验 `can_query_ai` 与 `can_view_file`**）：
  - 请求：`{"question": "...", "mode": "AUTO" | "SQL" | "RAG" | "HYBRID"}`
  - 响应：
    - `answer`：基于已检索证据生成的只读回答。
    - `route_used`：`SQL` | `RAG` | `HYBRID`。
    - `sql_executed`：实际执行的受控只读 SQL（如有）。
    - `sql_rows`：非聚合查询必须包含 `file_id`, `version_id`, `style_folder_code`, `filename`, `version_num`, `row_index`, `op_no`。
    - `sql_sources`：主查询与溯源查询必须在**同一 `REPEATABLE READ` 只读事务快照**内执行；对于普通查询或含 `GROUP BY` / `HAVING` 的聚合查询，须基于**实际被返回的结果集/分组键**（如将含 `GROUP BY / HAVING / LIMIT` 的分组键作为 CTE 关联 `v_active_style_sheets` 去重，不返回未命中 `HAVING` 或超出 `LIMIT` 的组；全局无分组聚合则基于同 `FROM / JOIN / WHERE / HAVING` 条件）提取溯源：`[{"file_id", "version_id", "style_folder_code", "filename", "version_num"}]`。
    - `rag_citations`：`[{"file_id", "version_id", "filename", "version_num", "page_number", "section_title", "snippet"}]`（PDF 提供 `page_number`，Word 提供 `section_title`）。
    - `index_warnings`：仅检查**可见、未删除文件（`f.is_deleted = FALSE`）的 `current_version_id`** 是否存在解析失败（`excel_diff_batches.to_version_id = f.current_version_id AND parse_status = 'FAILED_MANUAL'`）或索引未就绪/失败（`rag_documents.version_id = f.current_version_id AND index_status IN ('PENDING','PROCESSING','FAILED')`），向前端返回文件、版本号及状态列表（新版本未就绪或失败期间，SQL 与 RAG 继续读取上一有效版本并在本字段明确提示）。
- `GET /api/v1/audit-logs`（**仅管理员 `is_admin`**）：分页检索系统操作审计日志。

---

## 4. Excel `车间` 解析与 Diff 引擎契约

1. **正式工作表资格校验（唯一统一规则，覆盖首传、新版本与历史恢复）**：
   - 上传任何 `.xlsx` 时先做预检：若存在合法候选表（`has_candidates = true`），**无论位于哪个目录**，必须选择其中一个合法表名（`selected_sheet_name`）进入工序 Diff 与 SQL 入库；
   - 若工作簿中**零候选表**（`has_candidates = false`，如普通分析表、汇总表，即使放在 `工序表/` 下），允许用户确认按普通 `.xlsx` 保存（`selected_sheet_name = NULL`，跳过 Diff 与 SQL 入库）；若用户未确认普通保存且未提供合法表名则拒绝提交（`400`）。
   - 合法候选表规则：必须存在于当前工作簿，表名包含「车间」，且**不得为 `系统修改记录` 或 `车间初稿`**；跳过含 `#REF!` 的非目标辅助表。
2. **款号一致性校验**：
   - 提取 `D3` 客户款号（去首尾空白并折叠连续空白）与所属款号根目录名称（如 `SS27 DEMO-01`、`BRAND-A S5 001`）及空格分段后的主款号部分做不区分大小写比对；若 `D3` 非空且不匹配，返回警告提示（不阻断上传）。
3. **坐标、列位与有效末行边界（经真实样例核验）**：
   - 元数据：`D3` 客户款号、`F3` 客户、`I3` 款式、`A4` 生产组别、`G4` 业务员；第 9 行提取 `E9`（车间 GTM/车间工时）与 `I9`（总 GTM）。
   - 表头：第 12 行（仅 `D12:H12` 合并）；数据：第 13 行起**不合并**，连续读取至有效工序末尾（遇到 `A`~`D` 均为空且后续不再出现有效工序号/工序名称，或遇到尾部汇总行即止）。
   - 固定列位：`A` 工序号、`B` 部位、`C` 工种、`D` 工序名称、`F` 数值子列、`G` 数值子列、`I` 设备、`J` 级别、`K` 标准工时（公式）、`L` 工时（秒）、`M` 积分（公式）、`N` 限生产数、`O` 取消已生产数、`P` 设备分类、`Q`~`T` 调整-1~4。
4. **行匹配与备用工序规则（严格三阶段确定性顺序）**：
   - 空槽位判定：正则 `^备用工序\d+$`（去首尾空白）匹配的行均视为空槽位。
   - **Step 1（同工序号槽位转换优先）**：若相同 `工序号`（`A` 列，非空且在各自版本内唯一）在新旧版本均存在，且一侧为 `^备用工序\d+$`、另一侧为正式工序，直接生成 `ADD` 或 `DELETE`。
   - **Step 2（同工序号精确匹配与重复/空号边界）**：其余在各自版本内唯一的非空 `工序号` 精确匹配并对比字段变更；对于重复或空 `工序号` 行，**严禁跨行强行按工序号或模糊匹配**——仅当新旧版本同一 `row_index` 均为非备用工序时按行号直接对比，否则统一标记为 `MANUAL_CHECK` 交人工核对。
   - **Step 3（1对1 疑似改号匹配）**：对仍未匹配的唯一非空工序号正式工序行，先做统一文本归一化（`strip()`、内部连续空白折叠为单空格、转小写），要求归一化后 `部位(B)` 与 `工种(C)` 完全一致，且使用 `difflib.SequenceMatcher(None, old_op_name, new_op_name).ratio() >= 0.75`；将所有达标候选对按确定性顺序 `(-similarity, abs(old_row - new_row), old_row, new_row)` 排序并执行**严格 1 对 1 贪心匹配**，命中标记 `SUSPECT_OP_NO_CHANGE`（`is_confirmed = FALSE`），其余未配对行分别记为 `DELETE` / `ADD`。
5. **降噪与 `系统修改记录` 副本导出**：
   - 仅共享公式 `<shared si=...>` 索引或等价引用偏移变化产出 **0 条 Diff**；人填列（`B,C,D,F,G,I,J,L,N,O,P,Q,R,S,T`）若存在真实公式文本变更按字段记录；`K`、`M` 列无论是缓存值还是公式本身变更，均不逐行写入 `excel_diff_items`，统一在 `excel_diff_batches` 记录 `workshop_gtm` 与 `total_gtm` 前后值。
   - 导出副本时保留原文件全部工作表、行结构、公式与隐藏列，新建/更新 `系统修改记录` 并设置 `ws.sheet_state = 'hidden'`。
   - 异常保护：若上传解析失败，保留原始文件并记录 `parse_status = 'FAILED_MANUAL'`（不覆盖既有 `style_sheets`）。

---

## 5. 备份与恢复一致契约（运维）

- 每次备份生成唯一 `batch_id` 与一致点时间戳 `snapshot_ts`（严格遵循 PostgreSQL 16 快照生命周期）：
  1. **准备占位与删除冻结**：先通过独立事务写入 `backup_records(batch_id, status='PREPARING')`；在 `backup_records` 存在 `status='PREPARING'` 记录期间，任何 `PERMANENT_DELETE`、`RECYCLE_PURGE` 与孤立 `.bin` GC 一律暂缓物理删除；
  2. **导出快照与同快照清单（保持导出事务打开）**：开启 `REPEATABLE READ` 只读事务 A，调用 `SELECT pg_export_snapshot()` 取得 `snapshot_id`，并在同一事务 A 内查询全部现存 `file_versions` 清单（包含有效文件及 30 天内可恢复回收站文件）；
  3. **独立提交清单并由 `pg_dump` 接管快照**：通过另一独立数据库连接将清单写入 `backup_records(status='RUNNING', protection_manifest=...)` 并提交；在**事务 A 仍保持打开**的状态下启动 `pg_dump --snapshot=<snapshot_id> -Fc` 导出至 `/data/ie-backups/{batch_id}/db.dump`，待 `pg_dump` 完成（或确认已建立连接接管快照）后再关闭事务 A；
  4. **拷贝保护与校验**：拷贝物理文件至 `/data/ie-backups/{batch_id}/files/` 完成前，凡命中 `RUNNING` 保护清单的物理删除操作均继续暂缓；逐一核对清单内 `storage_path` 存在且抽样 SHA-256 一致后，方可将 `backup_records.status` 标记为 `READY_FOR_RESTORE`。
- 恢复演练必须选取状态为 `READY_FOR_RESTORE` 的同一 `batch_id` 同时恢复数据库与文件存储；具体定时周期与保留天数见 [PROJECT_BRIEF.md §10](file:///mnt/d/projects/ie-system/PROJECT_BRIEF.md) 待确认项。
