"use client";

import { useEffect, useState } from "react";
import { api, ApiClientError } from "../lib/api";
import type { DiffItemData, FileData, PermissionsMap, VersionDiff } from "../lib/types";

interface DiffModalProps {
  file: FileData;
  versionId: string;
  versionNum: number;
  permissions: PermissionsMap;
  isAdmin: boolean;
  onClose: () => void;
}

const CHANGE_LABELS: Record<string, { label: string; cls: string }> = {
  ADD: { label: "新增", cls: "badge-success" },
  MODIFY: { label: "修改", cls: "badge-info" },
  DELETE: { label: "删除", cls: "badge-danger" },
  SUSPECT_OP_NO_CHANGE: { label: "疑似改号", cls: "badge-warning" },
  MANUAL_CHECK: { label: "人工核对", cls: "badge-warning" },
};

const FIELD_LABELS: Record<string, string> = {
  operation: "整行工序",
  op_no: "工序号",
  part_name: "部位",
  work_type: "工种",
  op_name: "工序名称",
  val_f: "F列数值",
  val_g: "G列数值",
  machine: "设备",
  level: "级别",
  std_time: "标准工时",
  sec_time: "工时（秒）",
  score: "积分",
  limit_qty: "限生产数",
  cancel_qty: "取消已生产数",
  machine_category: "设备分类",
  adj_1: "调整-1",
  adj_2: "调整-2",
  adj_3: "调整-3",
  adj_4: "调整-4",
};

function fmtGtm(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "-";
  const num = Number(v);
  return Number.isFinite(num) ? num.toFixed(4) : String(v);
}

export function DiffModal({ file, versionId, versionNum, permissions, isAdmin, onClose }: DiffModalProps) {
  const [diff, setDiff] = useState<VersionDiff | null>(null);
  const [loading, setLoading] = useState(true);
  const [filterType, setFilterType] = useState<string>("ALL");
  const [editingReasons, setEditingReasons] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const canEdit = isAdmin || permissions.can_upload_version;
  const canDownload = isAdmin || permissions.can_download_file;

  async function loadDiff() {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getVersionDiff(file.id, versionId);
      setDiff(res);
      const map: Record<string, string> = {};
      for (const item of res.items) {
        map[item.id] = item.reason ?? "";
      }
      setEditingReasons(map);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "加载修改记录失败");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadDiff();
  }, [file.id, versionId]);

  async function handleSaveReason(item: DiffItemData) {
    setBusyId(item.id);
    setError(null);
    setNotice(null);
    try {
      const reasonText = (editingReasons[item.id] ?? "").trim();
      await api.patchDiffItem(item.id, { reason: reasonText || null });
      setNotice(`已更新第 ${item.row_index} 行修改原因`);
      await loadDiff();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "保存修改原因失败");
    } finally {
      setBusyId(null);
    }
  }

  async function handleSuspectAction(item: DiffItemData, action: "CONFIRM" | "REJECT") {
    const label = action === "CONFIRM" ? "确认工序号变更关联" : "驳回并拆分为独立删除/新增";
    if (!window.confirm(`确定对第 ${item.row_index} 行执行「${label}」吗？`)) return;
    setBusyId(item.id);
    setError(null);
    setNotice(null);
    try {
      const reasonText = (editingReasons[item.id] ?? "").trim();
      await api.patchDiffItem(item.id, {
        action,
        ...(reasonText ? { reason: reasonText } : {}),
      });
      setNotice(`已完成：${label}`);
      await loadDiff();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "处理疑似改号失败");
    } finally {
      setBusyId(null);
    }
  }

  async function handleExport() {
    setExporting(true);
    setError(null);
    try {
      const stem = file.filename.replace(/\.xlsx$/i, "");
      await api.exportWithChangelog(file.id, versionId, `${stem}_V${versionNum}_含系统修改记录.xlsx`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "导出含系统修改记录副本失败");
    } finally {
      setExporting(false);
    }
  }

  const batch = diff?.batch ?? null;
  const items = diff?.items ?? [];
  const filtered = filterType === "ALL" ? items : items.filter((i) => i.change_type === filterType);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-card"
        style={{ maxWidth: 1080, maxHeight: "90vh", display: "flex", flexDirection: "column" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, marginBottom: 12 }}>
          <div>
            <h2 style={{ margin: 0, fontSize: 18 }}>
              Excel 修改记录：{file.filename}（V{versionNum}）
            </h2>
            {batch && (
              <div className="muted" style={{ marginTop: 4 }}>
                正式工作表：<strong>{batch.sheet_name || "-"}</strong> · 车间 GTM：
                <span className="mono">
                  {fmtGtm(batch.workshop_gtm_before)} → {fmtGtm(batch.workshop_gtm_after)}
                </span>{" "}
                · 总 GTM：
                <span className="mono">
                  {fmtGtm(batch.total_gtm_before)} → {fmtGtm(batch.total_gtm_after)}
                </span>
                {batch.needs_manual_confirm_count > 0 && (
                  <span className="badge badge-warning" style={{ marginLeft: 8 }}>
                    待人工确认：{batch.needs_manual_confirm_count} 项
                  </span>
                )}
              </div>
            )}
          </div>
          <div className="actions-row">
            {canDownload && file.extension === "xlsx" && (
              <button className="btn btn-sm btn-primary" disabled={exporting} onClick={() => void handleExport()}>
                {exporting ? "导出中..." : "下载含隐藏修改记录副本"}
              </button>
            )}
            <button className="btn btn-sm" onClick={onClose}>
              关闭
            </button>
          </div>
        </div>

        {batch?.parse_status === "FAILED_MANUAL" && (
          <div className="alert alert-warning">
            <strong>解析降级（FAILED_MANUAL）：</strong>
            {batch.parse_message || "该工作簿无法安全解析，原始文件已保留，请人工核对。"}
          </div>
        )}
        {notice && <div className="alert alert-success">{notice}</div>}
        {error && <div className="alert alert-error">{error}</div>}

        <div className="actions-row" style={{ marginBottom: 10 }}>
          {["ALL", "ADD", "MODIFY", "DELETE", "SUSPECT_OP_NO_CHANGE", "MANUAL_CHECK"].map((t) => (
            <button
              key={t}
              className={`btn btn-sm ${filterType === t ? "btn-primary" : ""}`}
              onClick={() => setFilterType(t)}
            >
              {t === "ALL" ? `全部 (${items.length})` : CHANGE_LABELS[t]?.label || t}
            </button>
          ))}
        </div>

        <div className="table-wrap" style={{ overflowY: "auto", flex: 1 }}>
          {loading ? (
            <p className="muted">加载修改记录中...</p>
          ) : !batch ? (
            <p className="muted" style={{ padding: 20, textAlign: "center" }}>
              该版本无正式「车间」表修改记录（可能为普通 .xlsx 或首次上传基线）。
            </p>
          ) : filtered.length === 0 ? (
            <p className="muted" style={{ padding: 20, textAlign: "center" }}>
              {items.length === 0 ? "本版本相对上一有效版本无业务字段变更（0 噪点）。" : "当前筛选条件下无记录。"}
            </p>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>行号</th>
                  <th>工序号</th>
                  <th>工序 / 部位</th>
                  <th>字段</th>
                  <th>类型</th>
                  <th>修改前 → 修改后</th>
                  <th>修改原因与确认</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((item) => {
                  const meta = CHANGE_LABELS[item.change_type] || { label: item.change_type, cls: "badge-muted" };
                  const isSuspectUnconfirmed = item.change_type === "SUSPECT_OP_NO_CHANGE" && !item.is_confirmed;
                  return (
                    <tr key={item.id}>
                      <td className="mono">{item.row_index}</td>
                      <td className="mono">{item.op_no || "-"}</td>
                      <td>
                        <div>{item.op_name || "-"}</div>
                        <div className="muted">
                          {item.part_name || "-"} / {item.work_type || "-"}
                        </div>
                      </td>
                      <td>{FIELD_LABELS[item.field_name] || item.field_name}</td>
                      <td>
                        <span className={`badge ${meta.cls}`}>{meta.label}</span>
                        {item.change_type === "SUSPECT_OP_NO_CHANGE" && item.is_confirmed && (
                          <span className="badge badge-success" style={{ marginLeft: 4 }}>
                            已确认
                          </span>
                        )}
                      </td>
                      <td style={{ maxWidth: 260, wordBreak: "break-word" }}>
                        <span className="muted">{item.old_value ?? "(空)"}</span>
                        {" → "}
                        <strong>{item.new_value ?? "(空)"}</strong>
                      </td>
                      <td style={{ minWidth: 240 }}>
                        {canEdit ? (
                          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                            <div style={{ display: "flex", gap: 6 }}>
                              <input
                                className="input"
                                style={{ padding: "4px 8px", fontSize: 12 }}
                                placeholder="补充修改原因（选填）"
                                value={editingReasons[item.id] ?? ""}
                                onChange={(e) =>
                                  setEditingReasons((prev) => ({ ...prev, [item.id]: e.target.value }))
                                }
                              />
                              <button
                                className="btn btn-sm"
                                disabled={busyId === item.id}
                                onClick={() => void handleSaveReason(item)}
                              >
                                保存
                              </button>
                            </div>
                            {isSuspectUnconfirmed && (
                              <div className="actions-row">
                                <button
                                  className="btn btn-sm btn-primary"
                                  disabled={busyId === item.id}
                                  onClick={() => void handleSuspectAction(item, "CONFIRM")}
                                >
                                  确认改号
                                </button>
                                <button
                                  className="btn btn-sm btn-danger"
                                  disabled={busyId === item.id}
                                  onClick={() => void handleSuspectAction(item, "REJECT")}
                                >
                                  驳回拆分
                                </button>
                              </div>
                            )}
                          </div>
                        ) : (
                          <span>{item.reason || "-"}</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
