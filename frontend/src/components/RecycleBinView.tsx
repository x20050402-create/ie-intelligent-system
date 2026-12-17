"use client";

import { useEffect, useState } from "react";
import { api, ApiClientError, formatDateTime } from "../lib/api";
import type { FileData } from "../lib/types";

interface RecycleBinViewProps {
  isAdmin: boolean;
}

export function RecycleBinView({ isAdmin }: RecycleBinViewProps) {
  const [items, setItems] = useState<FileData[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmTarget, setConfirmTarget] = useState<FileData | null>(null);

  async function loadItems() {
    setLoading(true);
    setError(null);
    try {
      const list = await api.listRecycleBin();
      setItems(list);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "加载回收站失败");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadItems();
  }, []);

  async function handleRestore(file: FileData) {
    setBusyId(file.id);
    setError(null);
    setNotice(null);
    try {
      await api.restoreDeletedFile(file.id);
      setNotice(`已从回收站恢复「${file.filename}」`);
      await loadItems();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "恢复失败");
    } finally {
      setBusyId(null);
    }
  }

  async function handlePermanentDelete() {
    if (!confirmTarget) return;
    setBusyId(confirmTarget.id);
    setError(null);
    setNotice(null);
    try {
      await api.permanentDeleteFile(confirmTarget.id);
      setNotice(`已永久删除「${confirmTarget.filename}」及其全部历史版本`);
      setConfirmTarget(null);
      await loadItems();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "永久删除失败");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="card">
      <div className="toolbar">
        <div>
          <strong>回收站（30 天保留期）</strong>
          <div className="muted">删除的文件及全部历史版本保留 30 天，超期自动清理；永久删除仅限管理员二次确认。</div>
        </div>
        <button className="btn btn-sm" onClick={() => void loadItems()}>
          刷新
        </button>
      </div>

      <div style={{ padding: "12px 16px 0" }}>
        {notice && <div className="alert alert-success">{notice}</div>}
        {error && <div className="alert alert-error">{error}</div>}
      </div>

      <div className="table-wrap">
        {loading ? (
          <p className="muted" style={{ padding: 16 }}>
            加载回收站中...
          </p>
        ) : items.length === 0 ? (
          <p className="muted" style={{ padding: 24, textAlign: "center" }}>
            回收站为空。
          </p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>文件名</th>
                <th>版本数</th>
                <th>删除时间</th>
                <th>自动清理截止时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {items.map((f) => (
                <tr key={f.id}>
                  <td>
                    <strong>{f.filename}</strong>
                  </td>
                  <td>
                    <span className="badge badge-muted">V{f.current_version_num}</span>
                  </td>
                  <td className="muted">{formatDateTime(f.deleted_at)}</td>
                  <td className="muted">{formatDateTime(f.purge_after)}</td>
                  <td>
                    <div className="actions-row">
                      <button
                        className="btn btn-sm btn-primary"
                        disabled={busyId === f.id}
                        onClick={() => void handleRestore(f)}
                      >
                        恢复
                      </button>
                      {isAdmin && (
                        <button
                          className="btn btn-sm btn-danger"
                          disabled={busyId === f.id}
                          onClick={() => setConfirmTarget(f)}
                        >
                          永久删除
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {confirmTarget && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0, color: "var(--danger)" }}>二次确认：永久删除文件</h3>
            <p>
              确定要永久删除 <strong>{confirmTarget.filename}</strong> 及其全部历史版本吗？
            </p>
            <p className="muted">此操作不可撤销，物理文件将被彻底清除并记入系统审计日志。</p>
            <div className="actions-row" style={{ justifyContent: "flex-end", marginTop: 18 }}>
              <button className="btn" onClick={() => setConfirmTarget(null)} disabled={busyId !== null}>
                取消
              </button>
              <button
                className="btn btn-danger"
                onClick={() => void handlePermanentDelete()}
                disabled={busyId !== null}
              >
                {busyId ? "删除中..." : "我已知晓，确认永久删除"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
