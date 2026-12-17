"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, ApiClientError, formatDateTime } from "../lib/api";
import { PERMISSION_LIST, type AuditEntry, type AuditPage, type UserWithPermissions } from "../lib/types";

type AuditCategory = "IMPORTANT" | "AUTH" | "ALL";

const PERMISSION_LABELS: Record<string, string> = Object.fromEntries(
  PERMISSION_LIST.map((p) => [p.key, p.label]),
);

const ACTION_META: Record<string, { label: string; tone: "info" | "success" | "warning" | "danger" }> = {
  LOGIN: { label: "登录系统", tone: "success" },
  LOGIN_FAILED: { label: "登录失败", tone: "warning" },
  LOGIN_LOCKED: { label: "多次输错密码被锁定", tone: "danger" },
  LOGOUT: { label: "退出登录", tone: "info" },
  PASSWORD_CHANGED: { label: "修改本人密码", tone: "info" },
  PASSWORD_RESET: { label: "重置账号密码", tone: "warning" },
  USER_CREATED: { label: "新建成员账号", tone: "success" },
  PERMISSIONS_CHANGED: { label: "修改账号权限", tone: "warning" },
  CREATE_STYLE: { label: "新建款号目录", tone: "success" },
  CREATE_FOLDER: { label: "新建子文件夹", tone: "success" },
  RENAME_FOLDER: { label: "重命名目录", tone: "info" },
  DELETE_FOLDER: { label: "删除目录", tone: "danger" },
  UPLOAD_FILE: { label: "上传新文件", tone: "success" },
  UPLOAD_VERSION: { label: "上传新版本", tone: "success" },
  DOWNLOAD: { label: "下载文件", tone: "info" },
  CHECKOUT: { label: "检出锁定文件", tone: "warning" },
  CANCEL_CHECKOUT: { label: "取消检出解锁", tone: "info" },
  FORCE_UNLOCK: { label: "管理员强制解锁", tone: "warning" },
  RESTORE_VERSION: { label: "恢复历史版本", tone: "warning" },
  RENAME_MOVE: { label: "重命名或移动文件", tone: "info" },
  SOFT_DELETE: { label: "移入回收站", tone: "warning" },
  RESTORE_FILE: { label: "从回收站恢复", tone: "success" },
  PERMANENT_DELETE: { label: "永久删除文件", tone: "danger" },
  AI_QUERY: { label: "AI 智能问答", tone: "info" },
  NL2SQL_QUERY: { label: "AI 数据查询", tone: "info" },
};

const ACTION_OPTIONS = ["", ...Object.keys(ACTION_META)];

function strVal(detail: Record<string, unknown>, key: string): string {
  const val = detail[key];
  return typeof val === "string" || typeof val === "number" ? String(val) : "";
}

function formatAuditSummary(item: AuditEntry): string {
  const d = item.detail || {};
  switch (item.action) {
    case "LOGIN":
      return "成功登录系统";
    case "LOGIN_FAILED":
      return "用户名或密码验证未通过";
    case "LOGIN_LOCKED":
      return "连续 5 次密码错误，账号锁定 15 分钟";
    case "LOGOUT":
      return "主动退出系统";
    case "PASSWORD_CHANGED":
      return "修改了登录密码";
    case "PASSWORD_RESET":
      return strVal(d, "username")
        ? `重置了账号「${strVal(d, "username")}」的密码`
        : "重置了账号密码";
    case "USER_CREATED": {
      const uname = strVal(d, "username");
      const rname = strVal(d, "real_name");
      return uname ? `新建成员账号「${rname || uname}（${uname}）」` : "新建了成员账号";
    }
    case "PERMISSIONS_CHANGED": {
      const before = (d.before as Record<string, boolean> | undefined) || {};
      const after = (d.after as Record<string, boolean> | undefined) || {};
      const enabled: string[] = [];
      const disabled: string[] = [];
      for (const [k, afterVal] of Object.entries(after)) {
        if (before[k] !== afterVal) {
          const label = PERMISSION_LABELS[k] || k;
          if (afterVal) enabled.push(label);
          else disabled.push(label);
        }
      }
      const parts: string[] = [];
      if (enabled.length > 0) parts.push(`开启：${enabled.join("、")}`);
      if (disabled.length > 0) parts.push(`关闭：${disabled.join("、")}`);
      const targetUser = strVal(d, "username");
      const prefix = targetUser ? `调整「${targetUser}」权限 — ` : "调整权限 — ";
      return parts.length > 0 ? `${prefix}${parts.join("；")}` : `${prefix}无开关变化`;
    }
    case "CREATE_STYLE":
      return `创建了款号目录「${strVal(d, "style_code")}」`;
    case "CREATE_FOLDER":
      return `创建了子文件夹「${strVal(d, "name")}」`;
    case "RENAME_FOLDER":
      return `将目录「${strVal(d, "old_name")}」重命名为「${strVal(d, "new_name")}」`;
    case "DELETE_FOLDER": {
      const cnt = Number(d.deleted_files_count || 0);
      return cnt > 0
        ? `删除了目录「${strVal(d, "name")}」（连同 ${cnt} 个文件一并清除）`
        : `删除了目录「${strVal(d, "name")}」`;
    }
    case "UPLOAD_FILE": {
      const fn = strVal(d, "filename");
      const v = strVal(d, "version_num") || "1";
      const sheet = strVal(d, "selected_sheet_name");
      return `上传了文件「${fn}」（V${v}${sheet ? `，正式表：${sheet}` : ""}）`;
    }
    case "UPLOAD_VERSION": {
      const fn = strVal(d, "filename");
      const v = strVal(d, "version_num");
      const summary = strVal(d, "change_summary");
      return `发布了「${fn}」新版本 V${v}${summary ? `（${summary}）` : ""}`;
    }
    case "DOWNLOAD": {
      const fn = strVal(d, "filename");
      const v = strVal(d, "version_num");
      return fn ? `下载了文件「${fn}」${v ? `（V${v}）` : ""}` : "下载了文件";
    }
    case "CHECKOUT":
      return strVal(d, "filename") ? `检出锁定了文件「${strVal(d, "filename")}」` : "检出锁定了文件";
    case "CANCEL_CHECKOUT":
      return strVal(d, "filename") ? `取消了文件「${strVal(d, "filename")}」的检出锁定` : "取消了检出锁定";
    case "FORCE_UNLOCK": {
      const reason = strVal(d, "reason");
      return `管理员强制解锁了文件${reason ? `（原因：${reason}）` : ""}`;
    }
    case "RESTORE_VERSION": {
      const fromV = strVal(d, "from_version_num");
      const toV = strVal(d, "new_version_num") || strVal(d, "version_num");
      return `将历史版本${fromV ? ` V${fromV}` : ""} 恢复为新版本${toV ? ` V${toV}` : ""}`;
    }
    case "RENAME_MOVE": {
      const fn = strVal(d, "filename");
      return fn ? `重命名或移动了文件「${fn}」` : "重命名或移动了文件";
    }
    case "SOFT_DELETE":
      return strVal(d, "filename")
        ? `将文件「${strVal(d, "filename")}」移入回收站（保留 30 天）`
        : "将文件移入回收站（保留 30 天）";
    case "RESTORE_FILE":
      return strVal(d, "filename") ? `从回收站恢复了文件「${strVal(d, "filename")}」` : "从回收站恢复了文件";
    case "PERMANENT_DELETE":
      return strVal(d, "filename") ? `永久彻底删除了文件「${strVal(d, "filename")}」` : "永久彻底删除了文件";
    case "AI_QUERY":
    case "NL2SQL_QUERY": {
      const route = strVal(d, "route_used");
      const q = strVal(d, "question");
      return `发起了 AI 问答${route ? `（${route}）` : ""}${q ? `：${q.slice(0, 40)}` : ""}`;
    }
    default:
      return "已记录系统操作";
  }
}

export function AuditLogsView() {
  const [data, setData] = useState<AuditPage | null>(null);
  const [users, setUsers] = useState<UserWithPermissions[]>([]);
  const [page, setPage] = useState(1);
  const [category, setCategory] = useState<AuditCategory>("IMPORTANT");
  const [action, setAction] = useState("");
  const [userId, setUserId] = useState("");
  const [days, setDays] = useState<string>("7");
  const [qInput, setQInput] = useState("");
  const [activeQ, setActiveQ] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const pageSize = 20;

  useEffect(() => {
    void api
      .listUsers()
      .then((list) => setUsers(list))
      .catch(() => {});
  }, []);

  async function loadLogs() {
    setLoading(true);
    setError(null);
    try {
      const res = await api.listAuditLogs({
        page,
        pageSize,
        category,
        action: action || undefined,
        userId: userId || undefined,
        days: days ? Number(days) : undefined,
        q: activeQ || undefined,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "加载审计日志失败");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadLogs();
  }, [page, category, action, userId, days, activeQ]);

  function handleSearch(e: FormEvent) {
    e.preventDefault();
    setPage(1);
    setActiveQ(qInput.trim());
  }

  const totalPages = data ? Math.max(1, Math.ceil(data.total / pageSize)) : 1;

  return (
    <div className="card">
      <div className="toolbar" style={{ flexWrap: "wrap", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <strong>操作审计日志</strong>
            <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>
              共 {data?.total ?? 0} 条（数据库全量留底，只增不删改）
            </span>
          </div>
          <div style={{ display: "flex", gap: 4 }}>
            {(
              [
                ["IMPORTANT", "重要变更"],
                ["AUTH", "登录与安全"],
                ["ALL", "全部记录"],
              ] as [AuditCategory, string][]
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={`btn btn-sm ${category === key && !action ? "btn-primary" : ""}`}
                onClick={() => {
                  setCategory(key);
                  setAction("");
                  setPage(1);
                }}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="actions-row" style={{ flexWrap: "wrap" }}>
          <select
            className="select"
            style={{ width: 130 }}
            value={userId}
            onChange={(e) => {
              setPage(1);
              setUserId(e.target.value);
            }}
          >
            <option value="">全部操作人</option>
            {users.map((u) => (
              <option key={u.id} value={u.id}>
                {u.real_name}（{u.username}）
              </option>
            ))}
          </select>

          <select
            className="select"
            style={{ width: 115 }}
            value={days}
            onChange={(e) => {
              setPage(1);
              setDays(e.target.value);
            }}
          >
            <option value="1">近 24 小时</option>
            <option value="7">近 7 天</option>
            <option value="30">近 30 天</option>
            <option value="">全部时间</option>
          </select>

          <select
            className="select"
            style={{ width: 165 }}
            value={action}
            onChange={(e) => {
              setPage(1);
              setAction(e.target.value);
            }}
          >
            {ACTION_OPTIONS.map((opt) => (
              <option key={opt || "ALL"} value={opt}>
                {opt ? ACTION_META[opt]?.label || opt : "按具体操作筛选"}
              </option>
            ))}
          </select>

          <form onSubmit={handleSearch} style={{ display: "flex", gap: 4 }}>
            <input
              className="input"
              style={{ width: 170 }}
              placeholder="搜文件名 / 款号..."
              value={qInput}
              onChange={(e) => setQInput(e.target.value)}
            />
            <button type="submit" className="btn btn-sm">
              搜
            </button>
            {activeQ && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setQInput("");
                  setActiveQ("");
                  setPage(1);
                }}
              >
                清空
              </button>
            )}
          </form>

          <button className="btn btn-sm" onClick={() => void loadLogs()}>
            刷新
          </button>
        </div>
      </div>

      {error && (
        <div style={{ padding: "12px 16px 0" }}>
          <div className="alert alert-error">{error}</div>
        </div>
      )}

      <div className="table-wrap">
        {loading ? (
          <p className="muted" style={{ padding: 16 }}>
            加载日志中...
          </p>
        ) : !data || data.items.length === 0 ? (
          <p className="muted" style={{ padding: 24, textAlign: "center" }}>
            当前筛选条件下暂无记录。
          </p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th style={{ width: 165 }}>时间（北京时间）</th>
                <th style={{ width: 150 }}>操作人</th>
                <th style={{ width: 135 }}>操作类型</th>
                <th>操作说明</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((item) => {
                const meta = ACTION_META[item.action] || { label: item.action, tone: "info" as const };
                const actorLabel = item.actor_real_name
                  ? `${item.actor_real_name}（${item.actor_username}）`
                  : item.actor_username || "系统";
                return (
                  <tr key={item.id}>
                    <td className="muted" style={{ whiteSpace: "nowrap", padding: "7px 12px" }}>
                      {formatDateTime(item.created_at)}
                    </td>
                    <td style={{ whiteSpace: "nowrap", fontWeight: 500, padding: "7px 12px" }}>{actorLabel}</td>
                    <td style={{ whiteSpace: "nowrap", padding: "7px 12px" }}>
                      <span className={`badge badge-${meta.tone}`}>{meta.label}</span>
                    </td>
                    <td style={{ padding: "7px 12px" }}>{formatAuditSummary(item)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <div className="toolbar" style={{ borderTop: "1px solid var(--border)", borderBottom: "none" }}>
        <span className="muted">
          第 {page} / {totalPages} 页
        </span>
        <div className="actions-row">
          <button className="btn btn-sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
            上一页
          </button>
          <button className="btn btn-sm" disabled={page >= totalPages} onClick={() => setPage((p) => p + 1)}>
            下一页
          </button>
        </div>
      </div>
    </div>
  );
}
