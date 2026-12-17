"use client";

import { useState, type FormEvent } from "react";
import { api, ApiClientError } from "../lib/api";
import type { SessionState } from "../lib/types";

interface LoginViewProps {
  onSuccess: (session: SessionState) => void;
  notice?: string | null;
}

export function LoginView({ onSuccess, notice }: LoginViewProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!username.trim() || !password) {
      setError("请输入用户名和密码");
      return;
    }
    setLoading(true);
    try {
      const res = await api.login(username.trim(), password);
      onSuccess({
        accessToken: res.access_token,
        refreshToken: res.refresh_token,
        user: res.user,
        permissions: res.permissions,
        mustChangePassword: res.must_change_password,
      });
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(err.message);
      } else {
        setError("登录请求失败，请检查网络连接");
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="login-page">
      <div className="card login-card">
        <h1 style={{ margin: "0 0 6px", fontSize: 20 }}>IE 智能系统</h1>
        <p className="muted" style={{ margin: "0 0 20px" }}>
          IE 部门内部共享与版本协作平台（实名账号登录）
        </p>

        {notice && <div className="alert alert-success">{notice}</div>}
        {error && <div className="alert alert-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="form-field">
            <label htmlFor="username">用户名</label>
            <input
              id="username"
              className="input"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              placeholder="请输入实名账号"
              disabled={loading}
            />
          </div>

          <div className="form-field">
            <label htmlFor="password">密码</label>
            <input
              id="password"
              type="password"
              className="input"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              placeholder="请输入密码"
              disabled={loading}
            />
          </div>

          <button
            type="submit"
            className="btn btn-primary"
            style={{ width: "100%", padding: "9px 12px" }}
            disabled={loading}
          >
            {loading ? "登录中..." : "登录"}
          </button>
        </form>

        <p className="muted" style={{ marginTop: 16, marginBottom: 0 }}>
          忘记密码？请联系系统管理员重置临时密码（连续输错 5 次将锁定 15 分钟）。
        </p>
      </div>
    </div>
  );
}
