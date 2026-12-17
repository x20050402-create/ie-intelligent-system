# IE 智能系统运维与交接手册（OPS_MANUAL.md）

**文档版本：** V1.0  
**制定日期：** 2026-12-12  
**适用范围：** IE 部门五人试点及后续企业内网推广  
**前置规范：** [PROJECT_BRIEF.md](file:///mnt/d/projects/ie-system/PROJECT_BRIEF.md)、[ARCHITECTURE.md](file:///mnt/d/projects/ie-system/ARCHITECTURE.md)、[CONTRACT.md](file:///mnt/d/projects/ie-system/CONTRACT.md)（V1.5）、[DECISIONS.md](file:///mnt/d/projects/ie-system/DECISIONS.md)

---

## 1. 安全与部署红线（运维必读）

1. **禁止个人电脑对外提供服务**：正式五人试点**必须部署在公司批准的内网服务器或虚拟机上**，并经产品负责人批准后方可切换正式流量。
2. **禁止未经批准的数据外发**：默认配置 `EXTERNAL_LLM_APPROVED=false` 且 `LLM_PROVIDER=stub` 或内网模型地址；**未经公司与产品负责人书面批准，严禁开启外部大模型 API 外发**（涵盖原始文档及 SQL/RAG/Embedding 派生内容）。
3. **禁止向 Git 提交敏感文件**：`.gitignore` 已屏蔽 `.env`、`*.xlsx`、`*.xls`、`*.pdf`、`*.docx`、`data/`、`backups/`，提交前务必执行 `git status` 核查。
4. **原始上传文件不可修改**：所有上传版本均以不可变 `.bin` 存储于独立卷 `/data/ie-files`，数据库与文件存储分离；备份存放于独立卷 `/data/ie-backups`。

---

## 2. 系统架构与容器清单

通过 [docker-compose.yml](file:///mnt/d/projects/ie-system/docker-compose.yml) 编排 4 个容器：

| 服务名 | 镜像/构建 | 职责 | 持久化卷 / 端口 |
|---|---|---|---|
| `db` | `pgvector/pgvector:pg16-bookworm` | PostgreSQL 16 + `pgcrypto` + `vector(1024)` + `pg_trgm` | `postgres_data`（仅内网，不对外暴露） |
| `backend` | `./backend`（Python 3.13 + `postgresql-client-16`） | FastAPI 业务接口、Excel 解析/Diff/导出、受控 NL2SQL、RAG Worker、备份恢复 CLI | `ie_files:/data/ie-files`、`ie_backups:/data/ie-backups` |
| `frontend` | `./frontend`（Next.js App Router） | 登录/改密、账号权限、款号目录、Diff 核对、回收站、审计日志、AI 问答工作台 | 内部端口 `3000` |
| `nginx` | `nginx:stable-alpine` | 统一入口、52MB 上传限流（业务校验 50MB）、前后端反向代理 | `${IE_HTTP_BIND}:${IE_HTTP_PORT} -> 80` |

---

## 3. 首次部署与初始化流程

### 3.1 准备环境变量（`.env`）
在项目根目录复制模板并填写强密钥（`.env` 已被 `.gitignore` 忽略，**切勿提交**）：

```bash
cp .env.example .env
# 生成 64 位十六进制随机密钥示例：
openssl rand -hex 32
```

必填项：
- `POSTGRES_PASSWORD`：数据库主账号 `ie_app` 密码；
- `POSTGRES_READONLY_PASSWORD`：受控只读角色 `ie_readonly` 密码；
- `JWT_SECRET`：至少 32 字节的随机字符串；
- `IE_HTTP_BIND`：本地测试保持 `127.0.0.1`；公司批准的内网服务器改为内网监听 IP 或 `0.0.0.0`。

### 3.2 启动服务与执行迁移
```bash
docker compose up -d --build
docker compose ps
```
`backend` 启动时会自动执行 `alembic upgrade head`（包含 `0001_m0` 基础表/受控视图/`ie_readonly` 角色，以及 `0002_rag_chunks` 1024 维向量表与部分索引）。

### 3.3 配置 `ie_readonly` 只读角色密码（首次必做）
迁移创建了 `ie_readonly` 角色但默认无密码；启动后立即同步 `.env` 中的 `POSTGRES_READONLY_PASSWORD`：

```bash
docker compose exec db psql -U ie_app -d ie_system \
  -c "ALTER ROLE ie_readonly WITH PASSWORD '<替换为 .env 中的 POSTGRES_READONLY_PASSWORD>';"
```

验证权限隔离（应只允许读取两个受控视图，拒绝读取 `users`/`files`）：
```bash
docker compose exec db psql -U ie_readonly -d ie_system -c "SELECT count(*) FROM v_active_style_sheets;"
docker compose exec db psql -U ie_readonly -d ie_system -c "SELECT count(*) FROM users;"  # 必须报 permission denied
```

### 3.4 初始化管理员与 5 人实名账号
1. **初始化首位系统管理员**（首次登录将强制修改密码）：
   ```bash
   docker compose exec backend python3 -c "
   from app.core.security import hash_password
   from app.db.models import User, UserPermissions
   from app.db.session import session_factory
   with session_factory()() as db:
       admin = User(
           username='admin',
           real_name='系统管理员',
           password_hash=hash_password('<临时初始密码>'),
           is_admin=True,
           is_active=True,
           must_change_password=True,
       )
       db.add(admin)
       db.flush()
       db.add(UserPermissions(user_id=admin.id))
       db.commit()
   print('Admin initialized.')
   "
   ```
2. **创建其余 4 名实名成员账号**：管理员登录网页端，在「账号与权限」页面逐一创建 4 名实名账号并按需勾选 10 项动态权限开关（严禁多人共用账号）。

---

## 4. 大模型与 Embedding 接入切换（`EMBEDDING_DIM = 1024`）

根据 `DEC-015`，系统已锁定 1024 维向量空间，**接入的 Embedding 模型输出维度必须为 1024**（例如内网部署的 `BGE-M3`、`Qwen3-Embedding` 等）。

### 4.1 推荐方案：内网本地模型（Ollama / vLLM，OpenAI 兼容接口）
在 `.env` 中修改以下配置并重启 `backend`（无需开启外发审批开关）：
```env
LLM_PROVIDER=openai_compat
LLM_BASE_URL=http://<内网模型服务器IP>:<端口>/v1
LLM_CHAT_MODEL=qwen2.5:14b
LLM_API_KEY=not-needed
EMBEDDING_BASE_URL=http://<内网模型服务器IP>:<端口>/v1
EMBEDDING_MODEL=bge-m3
EMBEDDING_API_KEY=not-needed
EXTERNAL_LLM_APPROVED=false
```
```bash
docker compose up -d backend
```

### 4.2 外部大模型 API（仅在获批后启用）
若未来经公司与产品负责人正式批准使用外部商业 API，须同时设置：
```env
LLM_PROVIDER=openai_compat
EXTERNAL_LLM_APPROVED=true
```
未设置 `EXTERNAL_LLM_APPROVED=true` 时，配置公网 `LLM_BASE_URL` 将被后端安全门禁直接拦截。

---

## 5. 日常运维 SOP

### 5.1 管理员忘记密码 CLI 重置
在服务器宿主机执行：
```bash
docker compose exec backend python3 /deploy/scripts/reset_admin_pwd.py --username <管理员用户名>
```
脚本将交互式（或按参数）重置密码、强制下次登录改密、原子递增 `token_version` 使旧会话立即失效，并写入 `PASSWORD_RESET` 审计日志。

### 5.2 同批次数据库 + 文件存储备份（`backup.sh`）
严格遵循 `CONTRACT.md` §5 生命周期（`PREPARING` → 事务 A `pg_export_snapshot()` 保持打开 → `RUNNING` 保护清单 → `pg_dump --snapshot` → 文件拷贝与 SHA-256 核验 → `READY_FOR_RESTORE`）：

```bash
docker compose exec backend sh /deploy/scripts/backup.sh
```
成功后会输出唯一 `batch_id`（例如 `20261212_120000_...`），备份产物落盘在 `/data/ie-backups/<batch_id>/`（含 `db.dump`、`files/`、`manifest.json`）。

### 5.3 30 天回收站到期清理（`RECYCLE_PURGE`）
清理已超过 30 天（`purge_after <= now()`）的回收站文件（若正处于 `PREPARING`/`RUNNING` 备份保护窗口，将自动暂缓保护清单内文件的物理删除）：
```bash
docker compose exec backend sh /deploy/scripts/backup.sh purge
```

### 5.4 宿主机 Crontab 定时任务建议
具体周期与保留天数经确认后，可在公司服务器宿主机配置 `crontab -e`：
```cron
# 每日凌晨 02:00 执行同批次全量备份
0 2 * * * cd /opt/ie-system && docker compose exec -T backend sh /deploy/scripts/backup.sh >> /var/log/ie-backup.log 2>&1

# 每日凌晨 03:30 执行 30 天到期回收站清理
30 3 * * * cd /opt/ie-system && docker compose exec -T backend sh /deploy/scripts/backup.sh purge >> /var/log/ie-purge.log 2>&1
```

### 5.5 同批次全量恢复演练（`restore.sh`）
**安全约束**：`restore.sh` 仅允许恢复状态为 `READY_FOR_RESTORE` 且 `manifest.json` / `db.dump` / 所有 `.bin` SHA-256 100% 校验通过的批次，且要求目标数据库为空库、目标文件目录为新建或空目录（防止误覆盖线上数据）：

```bash
# 1. 创建独立空演练库
docker compose exec db psql -U ie_app -d postgres -c "CREATE DATABASE ie_system_drill;"

# 2. 执行同批次恢复与 100% SHA-256 对齐核验
docker compose exec backend sh /deploy/scripts/restore.sh <batch_id> \
  --target-db ie_system_drill \
  --target-dir /tmp/ie-restore-drill-<batch_id>
```
恢复完成后如为演练，可手动清理演练库与临时目录。

### 5.6 暂缓/重新启用 AI 知识库全量补建（`RAG_AUTO_INDEX` + `reindex_rag.py`）
- **一期仅用文件协作时**：可在 `.env` 中设置 `RAG_AUTO_INDEX=false` 并重启 `backend`，上传 PDF/Word 时仅安全保存原件，不占用后台 OCR/向量算力（Excel `车间` 表仍照常自动同步 SQL）。
- **后续开放 AI 问答时**：将 `.env` 改为 `RAG_AUTO_INDEX=true`、配置好本地 Ollama/内网模型地址并重启 `backend`，然后运行一键补建脚本批量为所有历史未索引文档建库：
  ```bash
  # 先预览待补建清单（不写入）
  docker compose exec backend python3 /deploy/scripts/reindex_rag.py --dry-run

  # 正式入队补建（含此前失败文档可加 --include-failed）
  docker compose exec backend python3 /deploy/scripts/reindex_rag.py --include-failed
  ```

---

## 6. 故障排查速查

| 现象 | 排查命令 / 处理方式 |
|---|---|
| `/api/v1/health` 异常 | `docker compose logs --tail=100 backend` |
| NL2SQL 报 `POSTGRES_READONLY_PASSWORD` 或认证失败 | 核对 `.env` 并重新执行 §3.3 `ALTER ROLE ie_readonly` |
| AI 问答顶部出现 `index_warnings` | 表示某最新上传的 Excel 解析为 `FAILED_MANUAL` 或 PDF/Word 正在后台切片/失败；期间系统自动回退读取上一有效版本，可在文件详情查看原因或重新上传规范文件 |
| 永久删除返回 `409 Conflict` | 当前正在进行同批次备份（`PREPARING`/`RUNNING` 保护窗口），等待备份完成进入 `READY_FOR_RESTORE` 后重试即可 |
| 成员忘记密码 | 由管理员在网页端「账号与权限」重置；若管理员本人忘记密码，使用 §5.1 CLI 重置 |

---

## 7. 正式上线前待确认项与运维交接清单

对照 [PROJECT_BRIEF.md §10](file:///mnt/d/projects/ie-system/PROJECT_BRIEF.md)，正式内网部署前需由产品负责人最终拍板以下运维参数：
1. **公司内网服务器/虚拟机配置与挂载路径**（确保 `/data/ie-files` 与 `/data/ie-backups` 位于不同物理磁盘或独立存储）。
2. **正式备份周期与保留天数**（建议每日增量/全量，保留 30~90 天）。
3. **5 个实名账号清单、管理员归属与 4 名成员初始权限模板**。
4. **内网大模型服务器地址**（或外部商业 API 书面外发审批）。
5. **Git 仓库托管位置与维护负责人**（交付代码仓库、本手册、`.env` 密钥保管方式及一次完整恢复演练记录）。

---

## 8. Windows 11 + WSL2 局域网一期试点与春节前整机迁移 SOP（对齐 `DEC-018`）

### 8.1 局域网开放前检查（勿擅自改动已验证的 `networkingMode=mirrored`）
1. 保留 `C:\Users\<用户名>\.wslconfig` 中的 `networkingMode=mirrored`（已验证跨设备可通，无需 `portproxy`）。
2. 用**管理员 PowerShell** 确认 Windows 防火墙对 TCP `8080` 的入站规则（仅放行公司内网专用配置文件）。
3. 经确认后将 `.env` 中 `IE_HTTP_BIND` 由 `127.0.0.1` 改为 `0.0.0.0` 并执行 `docker compose up -d nginx`，再用同事电脑访问 `http://<本机局域网IP>:8080` 验证（若运行 VPN/代理工具，须分别在开启与关闭状态下实测）。
4. 建议请公司网管在路由器为本机 MAC 配置 **DHCP 地址保留**，防止 IP 变动导致同事收藏地址失效。

### 8.2 日常防断线与异地备份要求
1. **防休眠设置**：Windows 设置 → 系统 → 电源与电池 → 插电时将「使设备进入睡眠状态」设为 **从不**；在 Docker Desktop 设置中开启 **Start Docker Desktop when you sign in to Windows**（容器已配置 `restart: unless-stopped`）。
2. **禁止明文上传个人公有云盘**：严禁将企业工艺单/数据库明文备份上传至个人百度网盘等外部公有云。建议每周执行一次 `backup.sh`，并将 `/data/ie-backups/<batch_id>` 拷贝至**专用移动硬盘或公司内部共享盘/NAS**；若经公司批准确需外存，须先使用 7-Zip/GPG 做强密码 AES-256 加密（含文件名加密）。

### 8.3 春节前整机无损迁移至公司留用电脑/服务器 SOP
1. 在原电脑通知全员暂停写入，执行一次最终同批次备份：
   ```bash
   docker compose exec backend sh /deploy/scripts/backup.sh
   ```
   记下输出的 `batch_id`，将该批次目录 `/data/ie-backups/<batch_id>`（含 `db.dump`、`files/`、`manifest.json`）拷入移动硬盘。
2. 在公司新主机拉取代码仓库、配置 `.env`，先启动空数据库 `docker compose up -d db`，创建空库并设置 `ie_readonly` 密码。
3. 将备份目录拷入新主机 `/data/ie-backups/<batch_id>`，执行 `restore.sh <batch_id>` 完成数据库与文件存储 100% SHA-256 对齐恢复，随后启动 `docker compose up -d` 并用 5 个实名账号抽检验证后正式切换访问地址。

---

## 9. 8081 独立 AI 开发调试环境启停与数据同步 SOP（DEC-019）

### 9.1 准备配置并核对操作目标

在项目根目录首次复制模板。已有 `.env.dev` 时直接检查该文件。

```bash
cp -n .env.dev.example .env.dev
```

在 `.env.dev` 中替换 PostgreSQL 主账号、`ie_readonly` 和 JWT 的占位值，使用专供开发环境的凭据。按 §4.1 填写从容器可达的内网模型地址与模型名，Embedding 输出须为 1024 维。离线测试可设 `LLM_PROVIDER=stub` 并留空模型地址。保持 `EXTERNAL_LLM_APPROVED=false`，遵守 §1 的数据外发限制。

**所有 8081 操作都使用以下命令前缀。执行前核对 `-p ie-system-dev`、`-f docker-compose.dev.yml` 和 `--env-file .env.dev`。漏写或错写 `-f`、`-p` 可能误操作 8080 试点。** 在 Bash 中从项目根目录执行，确认当前 shell 未导出试点的数据库密码、JWT 或模型变量，因为 shell 环境变量优先于 `.env.dev`。

```bash
ie_dev() {
  docker compose -p ie-system-dev -f docker-compose.dev.yml --env-file .env.dev "$@"
}
ie_dev config --quiet
```

8081 入口固定为 `127.0.0.1:8081`，自动建库固定为 `RAG_AUTO_INDEX=true`。开发项目网络为 `ie-system-dev_default`，三个数据卷分别为 `ie-system-dev_postgres_data`、`ie-system-dev_ie_files`、`ie-system-dev_ie_backups`。

### 9.2 启动、校验与停止

```bash
ie_dev up -d --build
ie_dev ps
curl --fail --silent --show-error http://127.0.0.1:8081/api/v1/health
```

确认 `ps` 中 nginx 映射为 `127.0.0.1:8081->80/tcp`，健康接口返回 `{"status":"ok"}`。首次启动由开发后端自动迁移数据库。按 §3.4 的初始化方式使用 `ie_dev exec backend` 创建单独的开发管理员。使用 `.env.dev` 的 `POSTGRES_READONLY_PASSWORD` 通过以下交互提示为开发库的 `ie_readonly` 设置密码。若修改了模板中的数据库账号或库名，替换命令中的相应值。

```bash
ie_dev exec db psql -U ie_app -d ie_system -c '\password ie_readonly'
```

停止开发服务并保留数据卷。下次可运行 `ie_dev up -d` 恢复服务。

```bash
ie_dev stop
```

日常启停严禁使用 `down -v`，它会删除对应项目的数据卷。

### 9.3 从 8080 单向同步调试样本

1. 优先准备合成样本。确需复现试点数据问题时，由具备下载权限的人员从 8080 下载经批准的文件版本副本，在批准的本地位置完成脱敏。源文件、版本记录和 8080 容器照常留在试点环境。
2. 登录 `http://127.0.0.1:8081`，用开发账号在对应款号和目录中上传副本。首次同步使用首传，后续同步使用上传新版本。同一批副本包含多个历史版本时，按版本先后上传。工序 `.xlsx` 上传时核对所选 `车间` 表，PDF/Word 上传后由 8081 自动创建 RAG 索引任务。
3. 在 8081 检查文件版本与 Excel 工序查询结果，确认 PDF/Word 索引及引用命中。对开发库中已有但尚未入队的文档，可先执行 `ie_dev exec backend python3 /deploy/scripts/reindex_rag.py --dry-run`，确认后去掉 `--dry-run` 入队补建。

此流程同步所选文件内容，账号、审计日志等仍由各自环境管理。严禁直挂 8080 数据卷、连接试点数据库执行调试或把调试结果回灌 8080。整库或同批次快照恢复须另行获批，并遵守 §5.5 的空库、空目录和完整性校验要求。
