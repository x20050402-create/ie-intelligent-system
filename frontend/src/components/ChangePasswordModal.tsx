"use client";

import { useState, type FormEvent } from "react";
import { api, ApiClientError } from "../lib/api";

interface ChangePasswordModalProps {
  forced: boolean;
  onChanged: () => void;
  onClose?: () => void;
  onLogout?: () => void;
}

export function ChangePasswordModal({ forced, onChanged, onClose, onLogout }: ChangePasswordModalProps) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!currentPassword || !newPassword) {
      setError("请填写当前密码和新密码");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("两次输入的新密码不一致");
      return;
    }
    if (newPassword === currentPassword) {
      setError("新密码必须与当前密码不同");
      return;
    }
    setLoading(true);
    try {
      await api.changePassword(currentPassword, newPassword);
      onChanged();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "修改密码失败");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="modal-backdrop">
      <div className="modal-card">
        <h2 style={{ margin: "0 0 8px", fontSize: 17 }}>
          {forced ? "首次登录 / 重置后强制修改密码" : "修改密码"}
        </h2>
        <p className="muted" style={{ margin: "0 0 16px" }}>
          {forced
            ? "为保障账号安全，继续使用系统前必须先修改初始/临时密码。修改成功后需使用新密码重新登录。"
            : "修改密码后当前所有会话将立即失效，需要使用新密码重新登录。"}
        </p>

        {error && <div className="alert alert-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="form-field">
            <label htmlFor="cur-pwd">当前密码</label>
            <input
              id="cur-pwd"
              type="password"
              className="input"
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              disabled={loading}
            />
          </div>

          <div className="form-field">
            <label htmlFor="new-pwd">新密码</label>
            <input
              id="new-pwd"
              type="password"
              className="input"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              disabled={loading}
            />
          </div>

          <div className="form-field">
            <label htmlFor="confirm-pwd">确认新密码</label>
            <input
              id="confirm-pwd"
              type="password"
              className="input"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              disabled={loading}
            />
          </div>

          <div className="actions-row" style={{ justifyContent: "flex-end", marginTop: 18 }}>
            {forced ? (
              onLogout && (
                <button type="button" className="btn" onClick={onLogout} disabled={loading}>
                  退出登录
                </button>
              )
            ) : (
              onClose && (
                <button type="button" className="btn" onClick={onClose} disabled={loading}>
                  取消
                </button>
              )
            )}
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading ? "提交中..." : "确认修改"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
