"use client";

import { useEffect, useState } from "react";
import { api, ApiClientError, loadSession, saveSession } from "../lib/api";
import type { SessionState } from "../lib/types";
import { AiWorkbenchView } from "./AiWorkbenchView";
import { AuditLogsView } from "./AuditLogsView";
import { ChangePasswordModal } from "./ChangePasswordModal";
import { FilesWorkspace } from "./FilesWorkspace";
import { LoginView } from "./LoginView";
import { RecycleBinView } from "./RecycleBinView";
import { UsersAdminView } from "./UsersAdminView";

type TabKey = "files" | "ai" | "recycle" | "users" | "audit";

export function IESystemApp() {
  const [session, setSession] = useState<SessionState | null>(null);
  const [hydrated, setHydrated] = useState(false);
  const [activeTab, setActiveTab] = useState<TabKey>("files");
  const [showChangePwd, setShowChangePwd] = useState(false);
  const [loginNotice, setLoginNotice] = useState<string | null>(null);

  async function syncSessionFromServer() {
    const current = loadSession();
    if (!current) return;
    try {
      const fresh = await api.me();
      const updated: SessionState = {
        ...current,
        user: fresh.user,
        permissions: fresh.permissions,
        mustChangePassword: fresh.must_change_password,
      };
      saveSession(updated);
      setSession(updated);
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 401) {
        saveSession(null);
        setSession(null);
        setLoginNotice("登录会话已过期或被重置，请重新登录。");
      }
    }
  }

  useEffect(() => {
    const initial = loadSession();
    setSession(initial);
    setHydrated(true);
    if (initial) {
      void syncSessionFromServer();
    }
  }, []);

  useEffect(() => {
    if (hydrated && session) {
      void syncSessionFromServer();
    }
  }, [activeTab]);

  function handleLoginSuccess(next: SessionState) {
    saveSession(next);
    setSession(next);
    setLoginNotice(null);
    setActiveTab("files");
  }

  async function handleLogout(notice?: string) {
    try {
      if (session) {
        await api.logout();
      }
    } catch {
      // ignore logout error if token already expired
    } finally {
      saveSession(null);
      setSession(null);
      setShowChangePwd(false);
      setLoginNotice(notice ?? null);
    }
  }

  function handlePasswordChanged() {
    saveSession(null);
    setSession(null);
    setShowChangePwd(false);
    setLoginNotice("密码已修改成功，请使用新密码重新登录。");
  }

  if (!hydrated) {
    return null;
  }

  if (!session) {
    return <LoginView onSuccess={handleLoginSuccess} notice={loginNotice} />;
  }

  const isAdmin = session.user.is_admin;
  const canViewRecycle = isAdmin || session.permissions.can_delete_file;
  const canUseAi = isAdmin || (session.permissions.can_query_ai && session.permissions.can_view_file);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-brand">
          <span>IE 智能系统</span>
          <span className="badge badge-info" style={{ fontSize: 11 }}>
            IE 协作与智能分析
          </span>
        </div>

        <nav className="topbar-nav">
          <button
            className={`nav-tab ${activeTab === "files" ? "active" : ""}`}
            onClick={() => setActiveTab("files")}
          >
            文件协作
          </button>
          {canUseAi && (
            <button
              className={`nav-tab ${activeTab === "ai" ? "active" : ""}`}
              onClick={() => setActiveTab("ai")}
            >
              AI 智能问答
            </button>
          )}
          {canViewRecycle && (
            <button
              className={`nav-tab ${activeTab === "recycle" ? "active" : ""}`}
              onClick={() => setActiveTab("recycle")}
            >
              回收站
            </button>
          )}
          {isAdmin && (
            <button
              className={`nav-tab ${activeTab === "users" ? "active" : ""}`}
              onClick={() => setActiveTab("users")}
            >
              账号与权限
            </button>
          )}
          {isAdmin && (
            <button
              className={`nav-tab ${activeTab === "audit" ? "active" : ""}`}
              onClick={() => setActiveTab("audit")}
            >
              操作审计
            </button>
          )}
        </nav>

        <div className="topbar-user">
          <span>
            {session.user.real_name}（{session.user.username}）
          </span>
          <button className="btn btn-sm btn-ghost-dark" onClick={() => setShowChangePwd(true)}>
            修改密码
          </button>
          <button className="btn btn-sm btn-ghost-dark" onClick={() => void handleLogout()}>
            退出
          </button>
        </div>
      </header>

      <main className="main-container">
        {session.mustChangePassword ? (
          <div className="card" style={{ padding: 24, textAlign: "center" }}>
            <p className="muted">请先完成首次登录强制密码修改后再进入系统。</p>
          </div>
        ) : activeTab === "files" ? (
          <FilesWorkspace user={session.user} permissions={session.permissions} />
        ) : activeTab === "ai" && canUseAi ? (
          <AiWorkbenchView permissions={session.permissions} isAdmin={isAdmin} />
        ) : activeTab === "recycle" && canViewRecycle ? (
          <RecycleBinView isAdmin={isAdmin} />
        ) : activeTab === "users" && isAdmin ? (
          <UsersAdminView />
        ) : activeTab === "audit" && isAdmin ? (
          <AuditLogsView />
        ) : (
          <div className="card" style={{ padding: 24 }}>
            <p className="muted">无权限访问此页面。</p>
          </div>
        )}
      </main>

      {(session.mustChangePassword || showChangePwd) && (
        <ChangePasswordModal
          forced={session.mustChangePassword}
          onChanged={handlePasswordChanged}
          onClose={() => setShowChangePwd(false)}
          onLogout={() => void handleLogout()}
        />
      )}
    </div>
  );
}
