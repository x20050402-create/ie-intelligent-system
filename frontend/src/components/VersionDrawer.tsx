"use client";

import { useEffect, useState } from "react";
import { api, ApiClientError, formatBytes, formatDateTime } from "../lib/api";
import type { FileData, PermissionsMap, VersionData } from "../lib/types";
import { DiffModal } from "./DiffModal";

interface VersionDrawerProps {
  file: FileData;
  permissions: PermissionsMap;
  isAdmin: boolean;
  onClose: () => void;
  onRestored: () => void;
}

export function VersionDrawer({ file, permissions, isAdmin, onClose, onRestored }: VersionDrawerProps) {
  const [versions, setVersions] = useState<VersionData[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [diffTarget, setDiffTarget] = useState<VersionData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const canDownload = isAdmin || permissions.can_download_file;
  const canRestore = isAdmin || permissions.can_restore_version;
  const canViewDiff = isAdmin || (permissions.can_view_file && permissions.can_view_history);
  const isLocked = file.lock_user_id !== null;
  const isXlsx = file.extension === "xlsx";

  async function loadVersions() {
    setLoading(true);
    setError(null);
    try {
      const list = await api.listVersions(file.id);
      setVersions(list);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "加载历史版本失败");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadVersions();
  }, [file.id]);

  async function handleDownload(v: VersionData) {
    setBusyId(v.id);
    setError(null);
    try {
      await api.downloadVersion(file.id, v.id, `V${v.version_num}_${file.filename}`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "下载失败");
    } finally {
      setBusyId(null);
    }
  }

  async function handleRestore(v: VersionData) {
    if (!window.confirm(`确认将 V${v.version_num} 恢复为新的最新版本吗？（不会删除已有历史记录）`)) {
      return;
    }
    setBusyId(v.id);
    setError(null);
    setInfo(null);
    try {
      const created = await api.restoreVersion(file.id, v.id);
      setInfo(`已由 V${v.version_num} 恢复并生成新版本 V${created.version_num}`);
      await loadVersions();
      onRestored();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "恢复历史版本失败");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-card" onClick={(e) => e.stopPropagation()}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
          <div>
            <h2 style={{ margin: 0, fontSize: 17 }}>历史版本：{file.filename}</h2>
            <div className="muted">
              当前版本：V{file.current_version_num}
              {isLocked ? " · 当前已检出锁定（锁定期间禁止恢复历史版本）" : ""}
            </div>
          </div>
          <button className="btn btn-sm" onClick={onClose}>
            关闭
          </button>
        </div>

        {info && <div className="alert alert-success">{info}</div>}
        {error && <div className="alert alert-error">{error}</div>}

        {loading ? (
          <p className="muted">加载版本列表中...</p>
        ) : versions.length === 0 ? (
          <p className="muted">暂无历史版本记录。</p>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {versions.map((v) => (
              <div key={v.id} className="card" style={{ padding: 12 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <div>
                    <span className="badge badge-info">V{v.version_num}</span>
                    {v.id === file.current_version_id && (
                      <span className="badge badge-success" style={{ marginLeft: 6 }}>
                        当前最新
                      </span>
                    )}
                    <span className="muted" style={{ marginLeft: 8 }}>
                      {formatDateTime(v.created_at)}
                    </span>
                  </div>
                  <div className="actions-row">
                    {isXlsx && canViewDiff && (
                      <button className="btn btn-sm" onClick={() => setDiffTarget(v)}>
                        修改记录
                      </button>
                    )}
                    {isXlsx && canDownload && (
                      <button
                        className="btn btn-sm"
                        disabled={busyId === v.id}
                        onClick={async () => {
                          setBusyId(v.id);
                          setError(null);
                          try {
                            const stem = file.filename.replace(/\.xlsx$/i, "");
                            await api.exportWithChangelog(file.id, v.id, `${stem}_V${v.version_num}_含系统修改记录.xlsx`);
                          } catch (err) {
                            setError(err instanceof ApiClientError ? err.message : "导出副本失败");
                          } finally {
                            setBusyId(null);
                          }
                        }}
                      >
                        含记录副本
                      </button>
                    )}
                    {canDownload && (
                      <button
                        className="btn btn-sm"
                        disabled={busyId === v.id}
                        onClick={() => void handleDownload(v)}
                      >
                        下载原件
                      </button>
                    )}
                    {canRestore && (
                      <button
                        className="btn btn-sm btn-primary"
                        disabled={busyId === v.id || isLocked}
                        title={isLocked ? "文件已检出锁定，解锁后才可恢复历史版本" : "恢复为新版本"}
                        onClick={() => void handleRestore(v)}
                      >
                        恢复为新版
                      </button>
                    )}
                  </div>
                </div>
                <div style={{ marginTop: 8, fontSize: 13 }}>
                  <strong>修改说明：</strong>
                  {v.change_summary}
                  {isXlsx && (
                    <span className="badge badge-muted" style={{ marginLeft: 8 }}>
                      正式表：{v.selected_sheet_name || "普通 .xlsx"}
                    </span>
                  )}
                </div>
                <div className="muted" style={{ marginTop: 4 }}>
                  大小：{formatBytes(v.file_size)} · SHA-256：<span className="mono">{v.sha256_hash.slice(0, 12)}...</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
      {diffTarget && (
        <DiffModal
          file={file}
          versionId={diffTarget.id}
          versionNum={diffTarget.version_num}
          permissions={permissions}
          isAdmin={isAdmin}
          onClose={() => setDiffTarget(null)}
        />
      )}
    </div>
  );
}
