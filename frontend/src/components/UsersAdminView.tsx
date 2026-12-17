"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, ApiClientError } from "../lib/api";
import { PERMISSION_LIST, type PermissionKey, type UserWithPermissions } from "../lib/types";

export function UsersAdminView() {
  const [users, setUsers] = useState<UserWithPermissions[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [tempPwdInfo, setTempPwdInfo] = useState<{ username: string; password: string } | null>(null);

  const [showCreate, setShowCreate] = useState(false);
  const [newUsername, setNewUsername] = useState("");
  const [newRealName, setNewRealName] = useState("");

  async function loadUsers() {
    setLoading(true);
    setError(null);
    try {
      const list = await api.listUsers();
      setUsers(list);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "加载账号列表失败");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadUsers();
  }, []);

  async function handleCreate(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    if (!newUsername.trim() || !newRealName.trim()) {
      setError("请填写用户名和真实姓名");
      return;
    }
    setBusyId("create");
    try {
      const created = await api.createUser(newUsername.trim(), newRealName.trim());
      setShowCreate(false);
      setNewUsername("");
      setNewRealName("");
      setTempPwdInfo({ username: created.username, password: created.temporary_password });
      setNotice(`已创建成员账号 ${created.username}（首次登录强制改密）`);
      await loadUsers();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "创建账号失败");
    } finally {
      setBusyId(null);
    }
  }

  async function handleTogglePermission(target: UserWithPermissions, key: PermissionKey) {
    setBusyId(target.id);
    setError(null);
    setNotice(null);
    const nextValue = !target.permissions[key];
    try {
      const updated = await api.updatePermissions(target.id, {
        ...target.permissions,
        [key]: nextValue,
      });
      setUsers((prev) => prev.map((u) => (u.id === target.id ? { ...u, permissions: updated } : u)));
      setNotice(`已更新 ${target.real_name}（${target.username}）权限，立即生效`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "修改权限失败");
    } finally {
      setBusyId(null);
    }
  }

  async function handleResetPassword(target: UserWithPermissions) {
    if (!window.confirm(`确认重置「${target.real_name} (${target.username})」的密码吗？其既有会话将立即失效。`)) {
      return;
    }
    setBusyId(target.id);
    setError(null);
    setNotice(null);
    try {
      const res = await api.resetUserPassword(target.id);
      setTempPwdInfo({ username: target.username, password: res.temporary_password });
      setNotice(`已重置 ${target.username} 的密码，请将临时密码线下告知成员`);
      await loadUsers();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "重置密码失败");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="card">
      <div className="toolbar">
        <div>
          <strong>账号与动态权限管理（仅管理员）</strong>
          <div className="muted">权限开关调整后实时生效并记入变更审计；成员忘记密码可在此重置临时密码。</div>
        </div>
        <button className="btn btn-sm btn-primary" onClick={() => setShowCreate(true)}>
          + 新建成员账号
        </button>
      </div>

      <div style={{ padding: "12px 16px 0" }}>
        {notice && <div className="alert alert-success">{notice}</div>}
        {error && <div className="alert alert-error">{error}</div>}
        {tempPwdInfo && (
          <div className="alert alert-warning">
            <strong>一次性临时密码（仅显示本次）：</strong>账号 <span className="mono">{tempPwdInfo.username}</span>{" "}
            临时密码为 <code className="mono" style={{ fontWeight: 700 }}>{tempPwdInfo.password}</code>
            <button
              className="btn btn-sm"
              style={{ marginLeft: 12 }}
              onClick={() => setTempPwdInfo(null)}
            >
              我已记录
            </button>
          </div>
        )}
      </div>

      <div className="table-wrap">
        {loading ? (
          <p className="muted" style={{ padding: 16 }}>
            加载账号列表中...
          </p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>实名 / 账号</th>
                <th>角色</th>
                <th>动态功能权限开关（10 项）</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id}>
                  <td>
                    <div>
                      <strong>{u.real_name}</strong>
                    </div>
                    <div className="muted mono">{u.username}</div>
                    {u.must_change_password && (
                      <span className="badge badge-warning" style={{ marginTop: 4 }}>
                        待首次改密
                      </span>
                    )}
                  </td>
                  <td>
                    {u.is_admin ? (
                      <span className="badge badge-info">系统管理员</span>
                    ) : (
                      <span className="badge badge-muted">普通成员</span>
                    )}
                  </td>
                  <td>
                    {u.is_admin ? (
                      <span className="muted">系统管理员默认拥有全部业务与管理权限</span>
                    ) : (
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                        {PERMISSION_LIST.map((p) => (
                          <label
                            key={p.key}
                            style={{
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                              padding: "3px 8px",
                              border: "1px solid var(--border)",
                              borderRadius: 6,
                              background: u.permissions[p.key] ? "#eff6ff" : "#fff",
                              cursor: busyId === u.id ? "wait" : "pointer",
                              fontSize: 12,
                            }}
                          >
                            <input
                              type="checkbox"
                              checked={Boolean(u.permissions[p.key])}
                              disabled={busyId === u.id}
                              onChange={() => void handleTogglePermission(u, p.key)}
                            />
                            {p.label}
                          </label>
                        ))}
                      </div>
                    )}
                  </td>
                  <td>
                    {!u.is_admin ? (
                      <button
                        className="btn btn-sm"
                        disabled={busyId === u.id}
                        onClick={() => void handleResetPassword(u)}
                      >
                        重置密码
                      </button>
                    ) : (
                      <span className="muted">服务器 CLI 重置</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {showCreate && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>新建成员账号</h3>
            <p className="muted">创建后系统自动生成一次性临时密码，成员首次登录必须修改密码。</p>
            <form onSubmit={handleCreate}>
              <div className="form-field">
                <label>用户名（登录账号）</label>
                <input
                  className="input"
                  placeholder="例如 zhangsan"
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                />
              </div>
              <div className="form-field">
                <label>真实姓名</label>
                <input
                  className="input"
                  placeholder="例如 张三"
                  value={newRealName}
                  onChange={(e) => setNewRealName(e.target.value)}
                />
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setShowCreate(false)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={busyId === "create"}>
                  创建账号
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
