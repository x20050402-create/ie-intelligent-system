"use client";

import { useState, type FormEvent } from "react";
import { api, ApiClientError } from "../lib/api";
import type { AiMode, AiQueryResponse, PermissionsMap } from "../lib/types";

interface AiWorkbenchViewProps {
  permissions: PermissionsMap;
  isAdmin: boolean;
}

const MODE_OPTIONS: { value: AiMode; label: string; desc: string }[] = [
  { value: "AUTO", label: "智能路由 (AUTO)", desc: "自动判断走 SQL、RAG 或混合查询" },
  { value: "SQL", label: "工序 SQL 查询", desc: "受控只读查询正式车间表工序与工时" },
  { value: "RAG", label: "文档 RAG 检索", desc: "检索 PDF/Word/SOP 工艺文档片段" },
  { value: "HYBRID", label: "SQL + RAG 混合", desc: "结合结构化工序数据与工艺文档综合回答" },
];

const EXAMPLES = [
  "查询所有款号的总 GTM 和车间 GTM",
  "列出工时（秒）最高的前 10 道工序",
  "检索 SOP 文档中的检验与缝制规范要求",
];

const STATUS_LABELS: Record<string, string> = {
  FAILED_MANUAL: "Excel 解析失败（人工核对）",
  PENDING: "文档排队索引中",
  PROCESSING: "文档正在向量化",
  FAILED: "文档索引失败",
};

export function AiWorkbenchView({ permissions, isAdmin }: AiWorkbenchViewProps) {
  const [mode, setMode] = useState<AiMode>("AUTO");
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<AiQueryResponse | null>(null);
  const [showSql, setShowSql] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const canDownload = isAdmin || permissions.can_download_file;

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const q = question.trim();
    if (!q) {
      setError("请输入要查询的问题");
      return;
    }
    setLoading(true);
    try {
      const res = await api.queryAi(q, mode);
      setResult(res);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "AI 查询失败");
    } finally {
      setLoading(false);
    }
  }

  async function handleDownloadCitation(fileId: string, versionId: string, filename: string) {
    setError(null);
    try {
      await api.downloadVersion(fileId, versionId, filename);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "下载引用文件失败");
    }
  }

  const sqlColumns = result && result.sql_rows.length > 0 ? Object.keys(result.sql_rows[0]) : [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="card" style={{ padding: 18 }}>
        <div style={{ marginBottom: 12 }}>
          <strong style={{ fontSize: 16 }}>IE 智能问答工作台（只读受控 · 双源溯源）</strong>
          <div className="muted">
            结构化工序数据走受控只读 SQL，非结构化 PDF/Word/SOP 走版本联动 RAG；所有回答严格基于已检索证据并标注来源。
          </div>
        </div>

        {error && <div className="alert alert-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="actions-row" style={{ marginBottom: 12 }}>
            {MODE_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                className={`btn btn-sm ${mode === opt.value ? "btn-primary" : ""}`}
                title={opt.desc}
                onClick={() => setMode(opt.value)}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div className="form-field">
            <textarea
              className="textarea"
              rows={3}
              placeholder="请输入自然语言问题，例如：查询 SS27 DEMO-01 的全部工序按工时降序，或检索相关 SOP 工艺标准..."
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              disabled={loading}
            />
          </div>

          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
            <div className="actions-row">
              <span className="muted">快捷示例：</span>
              {EXAMPLES.map((ex) => (
                <button
                  key={ex}
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setQuestion(ex)}
                >
                  {ex}
                </button>
              ))}
            </div>
            <button type="submit" className="btn btn-primary" disabled={loading}>
              {loading ? "检索分析中..." : "发起只读查询"}
            </button>
          </div>
        </form>
      </div>

      {result && (
        <>
          {result.index_warnings.length > 0 && (
            <div className="alert alert-warning" style={{ marginBottom: 0 }}>
              <strong>索引 / 解析状态提示：</strong>
              以下文件的最新版本尚未就绪或解析失败（本次查询已继续使用上一有效版本）：
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                {result.index_warnings.map((w) => (
                  <li key={`${w.file_id}-${w.version_id}`}>
                    {w.filename}（V{w.version_num}）— {STATUS_LABELS[w.index_status] || w.index_status}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* Answer Card */}
          <div className="card" style={{ padding: 18 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <strong>智能分析结果</strong>
              <span className="badge badge-info">实际路由：{result.route_used}</span>
            </div>
            <div style={{ whiteSpace: "pre-wrap", lineHeight: 1.7 }}>{result.answer}</div>
          </div>

          {/* SQL Evidence Panel */}
          {(result.sql_executed || result.sql_rows.length > 0 || result.sql_sources.length > 0) && (
            <div className="card">
              <div className="toolbar">
                <div>
                  <strong>SQL 结构化取证</strong>
                  <span className="muted" style={{ marginLeft: 8 }}>
                    返回 {result.sql_rows.length} 行 · 涉及 {result.sql_sources.length} 份工序表版本
                  </span>
                </div>
                <button className="btn btn-sm" onClick={() => setShowSql((s) => !s)}>
                  {showSql ? "折叠详情" : "展开 SQL 与数据表"}
                </button>
              </div>

              {showSql && (
                <div style={{ padding: 16 }}>
                  {result.sql_sources.length > 0 && (
                    <div style={{ marginBottom: 12, display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                      <span className="muted">数据溯源：</span>
                      {result.sql_sources.map((src) => (
                        <span key={`${src.file_id}-${src.version_id}`} className="badge badge-success">
                          {src.style_folder_code ? `${src.style_folder_code} / ` : ""}
                          {src.filename}（V{src.version_num}）
                        </span>
                      ))}
                    </div>
                  )}

                  {result.sql_executed && (
                    <pre
                      className="mono"
                      style={{
                        background: "#0f172a",
                        color: "#e2e8f0",
                        padding: 12,
                        borderRadius: 6,
                        overflowX: "auto",
                        fontSize: 12,
                        marginTop: 0,
                      }}
                    >
                      {result.sql_executed}
                    </pre>
                  )}

                  {result.sql_rows.length > 0 && (
                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            {sqlColumns.map((col) => (
                              <th key={col}>{col}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {result.sql_rows.map((row, idx) => (
                            <tr key={idx}>
                              {sqlColumns.map((col) => (
                                <td key={col} style={{ maxWidth: 260, wordBreak: "break-word" }}>
                                  {row[col] === null || row[col] === undefined ? "-" : String(row[col])}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* RAG Citations Panel */}
          {result.rag_citations.length > 0 && (
            <div className="card" style={{ padding: 16 }}>
              <strong style={{ display: "block", marginBottom: 10 }}>
                RAG 文档引用来源（{result.rag_citations.length} 条）
              </strong>
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {result.rag_citations.map((cit, idx) => (
                  <div key={`${cit.file_id}-${cit.version_id}-${idx}`} className="card" style={{ padding: 12 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <div>
                        <span className="badge badge-info">[{idx + 1}]</span>{" "}
                        <strong>{cit.filename}</strong>
                        <span className="badge badge-muted" style={{ marginLeft: 6 }}>
                          V{cit.version_num}
                        </span>
                        {cit.page_number !== null && (
                          <span className="muted" style={{ marginLeft: 8 }}>
                            第 {cit.page_number} 页
                          </span>
                        )}
                        {cit.section_title && (
                          <span className="muted" style={{ marginLeft: 8 }}>
                            章节：{cit.section_title}
                          </span>
                        )}
                      </div>
                      {canDownload && (
                        <button
                          className="btn btn-sm"
                          onClick={() => void handleDownloadCitation(cit.file_id, cit.version_id, cit.filename)}
                        >
                          下载原文
                        </button>
                      )}
                    </div>
                    <p style={{ margin: "8px 0 0", fontSize: 13, color: "#334155", whiteSpace: "pre-wrap" }}>
                      {cit.snippet}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
