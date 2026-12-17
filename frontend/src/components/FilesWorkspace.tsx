"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { api, ApiClientError, formatDateTime, MAX_UPLOAD_BYTES } from "../lib/api";
import type { FileData, FolderNode, PermissionsMap, PrecheckResult, UserView } from "../lib/types";
import { DiffModal } from "./DiffModal";
import { VersionDrawer } from "./VersionDrawer";

interface FilesWorkspaceProps {
  user: UserView;
  permissions: PermissionsMap;
}

function isValidFolderName(raw: string, maxLen: number): boolean {
  const cleaned = raw.trim();
  if (!cleaned || cleaned.length > maxLen || cleaned === "." || cleaned === "..") return false;
  return !/[\\/\0\x00-\x1f]/.test(cleaned);
}

function flattenFolders(node: FolderNode | null, depth = 0): { node: FolderNode; depth: number }[] {
  if (!node) return [];
  const res: { node: FolderNode; depth: number }[] = [{ node, depth }];
  for (const child of node.children) {
    res.push(...flattenFolders(child, depth + 1));
  }
  return res;
}

function flattenVisibleFolders(
  node: FolderNode | null,
  expandedIds: Set<string>,
  depth = 0,
): { node: FolderNode; depth: number; hasChildren: boolean }[] {
  if (!node) return [];
  const hasChildren = node.children.length > 0;
  const res: { node: FolderNode; depth: number; hasChildren: boolean }[] = [{ node, depth, hasChildren }];
  if (hasChildren && expandedIds.has(node.id)) {
    for (const child of node.children) {
      res.push(...flattenVisibleFolders(child, expandedIds, depth + 1));
    }
  }
  return res;
}

function collectAncestorIds(
  folderId: string,
  parentMap: Map<string, string | null>,
): string[] {
  const ancestors: string[] = [];
  let cur = parentMap.get(folderId) ?? null;
  while (cur) {
    ancestors.push(cur);
    cur = parentMap.get(cur) ?? null;
  }
  return ancestors;
}

export function FilesWorkspace({ user, permissions }: FilesWorkspaceProps) {
  const [tree, setTree] = useState<FolderNode | null>(null);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());
  const [selectedFolderId, setSelectedFolderId] = useState<string>("");
  const [files, setFiles] = useState<FileData[]>([]);
  const [searchQ, setSearchQ] = useState("");
  const [activeSearch, setActiveSearch] = useState("");
  const [loadingTree, setLoadingTree] = useState(true);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Modals / Drawer state
  const [showNewStyle, setShowNewStyle] = useState(false);
  const [styleCode, setStyleCode] = useState("");
  const [showNewSubfolder, setShowNewSubfolder] = useState(false);
  const [subfolderName, setSubfolderName] = useState("");
  const [renameFolderTarget, setRenameFolderTarget] = useState<FolderNode | null>(null);
  const [renameFolderName, setRenameFolderName] = useState("");
  const [showUpload, setShowUpload] = useState(false);
  const [uploadFileObj, setUploadFileObj] = useState<File | null>(null);
  const [uploadTargetFolderId, setUploadTargetFolderId] = useState<string>("");
  const [uploadSummary, setUploadSummary] = useState("首次上传");
  const [uploadPrecheck, setUploadPrecheck] = useState<PrecheckResult | null>(null);
  const [uploadSheet, setUploadSheet] = useState<string>("");
  const [uploadPlainConfirm, setUploadPlainConfirm] = useState(false);
  const [prechecking, setPrechecking] = useState(false);
  const [versionTarget, setVersionTarget] = useState<FileData | null>(null);
  const [newVersionFile, setNewVersionFile] = useState<File | null>(null);
  const [newVersionSummary, setNewVersionSummary] = useState("");
  const [versionPrecheck, setVersionPrecheck] = useState<PrecheckResult | null>(null);
  const [versionSheet, setVersionSheet] = useState<string>("");
  const [versionPlainConfirm, setVersionPlainConfirm] = useState(false);
  const [renameTarget, setRenameTarget] = useState<FileData | null>(null);
  const [renameName, setRenameName] = useState("");
  const [renameFolderId, setRenameFolderId] = useState("");
  const [forceUnlockTarget, setForceUnlockTarget] = useState<FileData | null>(null);
  const [unlockReason, setUnlockReason] = useState("");
  const [historyFile, setHistoryFile] = useState<FileData | null>(null);
  const [quickDiffFile, setQuickDiffFile] = useState<FileData | null>(null);
  const [busy, setBusy] = useState(false);

  const isAdmin = user.is_admin;
  const canCreateFolder = isAdmin || permissions.can_create_folder;
  const canUploadFile = isAdmin || permissions.can_upload_file;
  const canUploadVersion = isAdmin || permissions.can_upload_version;
  const canDownload = isAdmin || permissions.can_download_file;
  const canViewHistory = isAdmin || permissions.can_view_history;
  const canRenameMove = isAdmin || permissions.can_rename_move;
  const canDelete = isAdmin || permissions.can_delete_file;

  const flatFolders = useMemo(() => flattenFolders(tree), [tree]);
  const parentMap = useMemo(() => {
    const map = new Map<string, string | null>();
    for (const { node } of flatFolders) {
      map.set(node.id, node.parent_id);
    }
    return map;
  }, [flatFolders]);
  const folderNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const { node } of flatFolders) {
      map.set(node.id, node.name);
    }
    return map;
  }, [flatFolders]);
  const visibleFolders = useMemo(
    () => flattenVisibleFolders(tree, expandedIds),
    [tree, expandedIds],
  );
  const selectedFolder = useMemo(
    () => flatFolders.find((item) => item.node.id === selectedFolderId)?.node ?? null,
    [flatFolders, selectedFolderId],
  );
  const searchHighlights = useMemo(() => {
    const counts = new Map<string, number>();
    const matched = new Set<string>();
    const q = activeSearch.trim().toLowerCase();
    if (!q) return { counts, matched };
    for (const file of files) {
      counts.set(file.folder_id, (counts.get(file.folder_id) ?? 0) + 1);
      matched.add(file.folder_id);
    }
    for (const { node } of flatFolders) {
      if (
        node.folder_type !== "ROOT" &&
        (node.name.toLowerCase().includes(q) || (node.style_code && node.style_code.toLowerCase().includes(q)))
      ) {
        matched.add(node.id);
      }
    }
    return { counts, matched };
  }, [activeSearch, files, flatFolders]);

  useEffect(() => {
    if (!activeSearch || searchHighlights.matched.size === 0) return;
    setExpandedIds((prev) => {
      const next = new Set(prev);
      for (const id of searchHighlights.matched) {
        for (const anc of collectAncestorIds(id, parentMap)) {
          next.add(anc);
        }
      }
      return next;
    });
  }, [activeSearch, searchHighlights, parentMap]);

  function toggleExpand(folderId: string) {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(folderId)) {
        next.delete(folderId);
      } else {
        next.add(folderId);
      }
      return next;
    });
  }

  function expandAllFolders() {
    setExpandedIds(new Set(flatFolders.filter((f) => f.node.children.length > 0).map((f) => f.node.id)));
  }

  function collapseAllFolders() {
    if (!tree) return;
    setExpandedIds(new Set([tree.id]));
  }

  async function refreshTree(keepSelectedId?: string) {
    setLoadingTree(true);
    try {
      const root = await api.getFolderTree();
      setTree(root);
      setExpandedIds((prev) => {
        const next = new Set(prev);
        next.add(root.id);
        if (keepSelectedId) {
          const all = flattenFolders(root);
          const pMap = new Map<string, string | null>(all.map((f) => [f.node.id, f.node.parent_id]));
          for (const anc of collectAncestorIds(keepSelectedId, pMap)) {
            next.add(anc);
          }
          next.add(keepSelectedId);
        }
        return next;
      });
      if (keepSelectedId) {
        setSelectedFolderId(keepSelectedId);
      } else if (!selectedFolderId) {
        setSelectedFolderId(root.id);
      }
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "加载目录树失败");
    } finally {
      setLoadingTree(false);
    }
  }

  async function refreshFiles(folderId?: string, q?: string) {
    const targetFolder = folderId ?? selectedFolderId;
    const targetQ = q ?? activeSearch;
    setLoadingFiles(true);
    try {
      const list = await api.listFiles(
        targetQ ? { q: targetQ } : targetFolder ? { folderId: targetFolder } : {},
      );
      setFiles(list);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "加载文件列表失败");
    } finally {
      setLoadingFiles(false);
    }
  }

  useEffect(() => {
    void refreshTree();
  }, []);

  useEffect(() => {
    if (selectedFolderId || activeSearch) {
      void refreshFiles(selectedFolderId, activeSearch);
    }
  }, [selectedFolderId, activeSearch]);

  function clearFeedback() {
    setError(null);
    setNotice(null);
  }

  async function handleCreateStyle(e: FormEvent) {
    e.preventDefault();
    clearFeedback();
    const code = styleCode.trim().replace(/\s+/g, " ").toUpperCase();
    if (!isValidFolderName(code, 64)) {
      setError("请输入合法的款号名称（不能包含 /、\\ 等非法字符，例如 SS27 DEMO-01、BRAND-A S5 001、秋冬 2026翻单-1）");
      return;
    }
    setBusy(true);
    try {
      const created = await api.createStyleFolder(code);
      setShowNewStyle(false);
      setStyleCode("");
      setNotice(`已创建款号目录「${created.name}」及 工序表、工艺单、其他资料 三个标准子目录`);
      await refreshTree(created.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "新建款号失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleRenameFolder(e: FormEvent) {
    e.preventDefault();
    clearFeedback();
    if (!renameFolderTarget) return;
    const maxLen = renameFolderTarget.folder_type === "STYLE_ROOT" ? 64 : 128;
    const rawNext = renameFolderName.trim().replace(/\s+/g, " ");
    const nextName = renameFolderTarget.folder_type === "STYLE_ROOT" ? rawNext.toUpperCase() : rawNext;
    if (!isValidFolderName(nextName, maxLen)) {
      setError("目录名称无效（不能包含 /、\\ 等非法路径字符）");
      return;
    }
    if (nextName === renameFolderTarget.name) {
      setRenameFolderTarget(null);
      return;
    }
    setBusy(true);
    try {
      const updated = await api.renameFolder(renameFolderTarget.id, nextName);
      setRenameFolderTarget(null);
      setNotice(`已将目录重命名为「${updated.name}」`);
      await refreshTree(updated.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "重命名目录失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteFolder(target: FolderNode) {
    if (
      !window.confirm(
        `确认删除目录「${target.name}」吗？\n将连同该目录下的所有子目录与全部文件（含历史版本）一并彻底删除且无法恢复！`,
      )
    ) {
      return;
    }
    clearFeedback();
    setBusy(true);
    try {
      await api.deleteFolder(target.id);
      setNotice(`已删除目录「${target.name}」`);
      const fallbackId = target.parent_id ?? tree?.id;
      await refreshTree(fallbackId);
      await refreshFiles(fallbackId, "");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "删除目录失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateSubfolder(e: FormEvent) {
    e.preventDefault();
    clearFeedback();
    if (!selectedFolder || selectedFolder.folder_type === "ROOT") {
      setError("请先选择一个款号子目录或通用IE资料目录");
      return;
    }
    setBusy(true);
    try {
      const created = await api.createSubfolder(selectedFolder.id, subfolderName.trim());
      setShowNewSubfolder(false);
      setSubfolderName("");
      setNotice(`已创建子目录 ${created.name}`);
      await refreshTree(created.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "创建子目录失败");
    } finally {
      setBusy(false);
    }
  }

  async function runPrecheck(
    file: File | null,
    folderId: string | undefined,
    mode: "upload" | "version",
  ) {
    if (mode === "upload") {
      setUploadPrecheck(null);
      setUploadSheet("");
      setUploadPlainConfirm(false);
    } else {
      setVersionPrecheck(null);
      setVersionSheet("");
      setVersionPlainConfirm(false);
    }
    if (!file || !file.name.toLowerCase().endsWith(".xlsx")) return;
    if (file.size > MAX_UPLOAD_BYTES) {
      setError("单文件大小不能超过 50 MB");
      return;
    }
    setPrechecking(true);
    setError(null);
    try {
      const res = await api.precheckExcel(file, folderId);
      if (mode === "upload") {
        setUploadPrecheck(res);
        setUploadSheet(res.recommended_sheet_name ?? res.candidates[0]?.sheet_name ?? "");
      } else {
        setVersionPrecheck(res);
        setVersionSheet(res.recommended_sheet_name ?? res.candidates[0]?.sheet_name ?? "");
      }
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Excel 工作表预检失败");
    } finally {
      setPrechecking(false);
    }
  }

  const needsManualSubfolderPick = Boolean(
    selectedFolder && selectedFolder.folder_type === "STYLE_ROOT" && selectedFolder.children.length > 0,
  );

  const suggestedStyleSubfolder = useMemo(() => {
    if (!needsManualSubfolderPick || !selectedFolder || !uploadFileObj) return null;
    const name = uploadFileObj.name;
    const findChild = (target: string) => selectedFolder.children.find((c) => c.name === target) ?? null;
    if (uploadPrecheck?.has_candidates === true || name.includes("工序")) {
      return findChild("工序表");
    }
    if (name.includes("工艺") || name.includes("制单")) {
      return findChild("工艺单");
    }
    return findChild("其他资料") ?? selectedFolder.children[0] ?? null;
  }, [needsManualSubfolderPick, selectedFolder, uploadFileObj, uploadPrecheck]);

  async function handleUploadFile(e: FormEvent) {
    e.preventDefault();
    clearFeedback();
    const targetFolderId = needsManualSubfolderPick ? uploadTargetFolderId : selectedFolderId;
    if (!uploadFileObj) {
      setError("请选择要上传的文件");
      return;
    }
    if (!targetFolderId) {
      setError("请手动选择并确认该文件要保存到的具体文件夹");
      return;
    }
    if (uploadFileObj.size > MAX_UPLOAD_BYTES) {
      setError("单文件大小不能超过 50 MB");
      return;
    }
    const isXlsx = uploadFileObj.name.toLowerCase().endsWith(".xlsx");
    if (isXlsx && uploadPrecheck?.has_candidates === true && !uploadSheet) {
      setError("请先确认正式「车间」工作表");
      return;
    }
    if (isXlsx && uploadPrecheck?.has_candidates === false && !uploadPlainConfirm) {
      setError("未检测到合法「车间」表，请勾选确认按普通 .xlsx 保存");
      return;
    }
    setBusy(true);
    try {
      const created = await api.uploadFile(
        targetFolderId,
        uploadFileObj,
        uploadSummary.trim() || "首次上传",
        isXlsx
          ? {
              selectedSheetName: uploadPrecheck?.has_candidates ? uploadSheet : null,
              confirmPlainXlsx: uploadPrecheck?.has_candidates === false ? uploadPlainConfirm : false,
            }
          : undefined,
      );
      setShowUpload(false);
      setUploadFileObj(null);
      setUploadTargetFolderId("");
      setUploadSummary("首次上传");
      setUploadPrecheck(null);
      const savedFolderName = folderNameById.get(targetFolderId);
      setNotice(
        created.parse_status === "FAILED_MANUAL"
          ? `已上传 ${created.filename}（V${created.current_version_num}），但解析降级（FAILED_MANUAL）：${created.parse_message || "请人工核对"}`
          : `已上传文件 ${created.filename}（V${created.current_version_num}）${savedFolderName ? ` 至「${savedFolderName}」` : ""}`,
      );
      await refreshFiles();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "文件上传失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleCheckout(file: FileData) {
    clearFeedback();
    setBusy(true);
    try {
      await api.checkoutFile(file.id);
      setNotice(`已检出锁定 ${file.filename}，现在可以上传新版本`);
      await refreshFiles();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "检出失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleCancelCheckout(file: FileData) {
    clearFeedback();
    setBusy(true);
    try {
      await api.cancelCheckout(file.id);
      setNotice(`已取消检出 ${file.filename}`);
      await refreshFiles();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "取消检出失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleUploadNewVersion(e: FormEvent) {
    e.preventDefault();
    clearFeedback();
    if (!versionTarget || !newVersionFile) {
      setError("请选择新版本文件");
      return;
    }
    if (newVersionFile.size > MAX_UPLOAD_BYTES) {
      setError("单文件大小不能超过 50 MB");
      return;
    }
    if (!newVersionSummary.trim()) {
      setError("请填写本次修改说明");
      return;
    }
    const isXlsx = versionTarget.extension === "xlsx" || newVersionFile.name.toLowerCase().endsWith(".xlsx");
    if (isXlsx && versionPrecheck?.has_candidates === true && !versionSheet) {
      setError("请先确认正式「车间」工作表");
      return;
    }
    if (isXlsx && versionPrecheck?.has_candidates === false && !versionPlainConfirm) {
      setError("未检测到合法「车间」表，请勾选确认按普通 .xlsx 保存");
      return;
    }
    setBusy(true);
    try {
      const v = await api.uploadVersion(
        versionTarget.id,
        newVersionFile,
        newVersionSummary.trim(),
        isXlsx
          ? {
              selectedSheetName: versionPrecheck?.has_candidates ? versionSheet : null,
              confirmPlainXlsx: versionPrecheck?.has_candidates === false ? versionPlainConfirm : false,
            }
          : undefined,
      );
      setVersionTarget(null);
      setNewVersionFile(null);
      setNewVersionSummary("");
      setVersionPrecheck(null);
      setNotice(
        v.parse_status === "FAILED_MANUAL"
          ? `已发布 ${versionTarget.filename} V${v.version_num}（自动解锁），但解析降级：${v.parse_message || "请人工核对"}`
          : `已发布 ${versionTarget.filename} 新版本 V${v.version_num}，文件已自动解锁`,
      );
      await refreshFiles();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "上传新版本失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleForceUnlock(e: FormEvent) {
    e.preventDefault();
    clearFeedback();
    if (!forceUnlockTarget || !unlockReason.trim()) {
      setError("请填写强制解锁原因");
      return;
    }
    setBusy(true);
    try {
      await api.forceUnlock(forceUnlockTarget.id, unlockReason.trim());
      setNotice(`已强制解除 ${forceUnlockTarget.filename} 的检出锁定`);
      setForceUnlockTarget(null);
      setUnlockReason("");
      await refreshFiles();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "强制解锁失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleRenameMove(e: FormEvent) {
    e.preventDefault();
    clearFeedback();
    if (!renameTarget) return;
    const payload: { filename?: string; folder_id?: string } = {};
    if (renameName.trim() && renameName.trim() !== renameTarget.filename) {
      payload.filename = renameName.trim();
    }
    if (renameFolderId && renameFolderId !== renameTarget.folder_id) {
      payload.folder_id = renameFolderId;
    }
    if (!payload.filename && !payload.folder_id) {
      setRenameTarget(null);
      return;
    }
    setBusy(true);
    try {
      await api.patchFile(renameTarget.id, payload);
      setNotice(`已更新文件 ${renameTarget.filename}`);
      setRenameTarget(null);
      await refreshFiles();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "重命名或移动失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleSoftDelete(file: FileData) {
    if (!window.confirm(`确认将「${file.filename}」移入回收站吗？（保留 30 天可恢复）`)) return;
    clearFeedback();
    setBusy(true);
    try {
      await api.softDeleteFile(file.id);
      setNotice(`已将 ${file.filename} 移入回收站`);
      await refreshFiles();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleDownloadLatest(file: FileData) {
    if (!file.current_version_id) return;
    clearFeedback();
    try {
      await api.downloadVersion(file.id, file.current_version_id, file.filename);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "下载失败");
    }
  }

  return (
    <div>
      {notice && <div className="alert alert-success">{notice}</div>}
      {error && <div className="alert alert-error">{error}</div>}

      <div className="workspace-grid">
        {/* Left Folder Tree */}
        <aside className="card folder-panel">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8, gap: 6 }}>
            <strong>目录结构</strong>
            <div style={{ display: "flex", gap: 4 }}>
              <button type="button" className="btn btn-sm" onClick={expandAllFolders} title="展开全部目录">
                展开
              </button>
              <button type="button" className="btn btn-sm" onClick={collapseAllFolders} title="收起全部目录">
                收起
              </button>
              {canCreateFolder && (
                <button className="btn btn-sm btn-primary" onClick={() => setShowNewStyle(true)}>
                  + 新建款号
                </button>
              )}
            </div>
          </div>

          {canCreateFolder && selectedFolder && selectedFolder.folder_type !== "ROOT" && (
            <button
              className="btn btn-sm"
              style={{ width: "100%", marginBottom: 8 }}
              onClick={() => setShowNewSubfolder(true)}
            >
              + 在「{selectedFolder.name}」下建子目录
            </button>
          )}

          {selectedFolder &&
            selectedFolder.folder_type !== "ROOT" &&
            selectedFolder.folder_type !== "GENERAL" &&
            (canRenameMove || canDelete) && (
              <div style={{ display: "flex", gap: 6, marginBottom: 10 }}>
                {canRenameMove && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    style={{ flex: 1 }}
                    onClick={() => {
                      setRenameFolderTarget(selectedFolder);
                      setRenameFolderName(selectedFolder.name);
                    }}
                  >
                    重命名目录
                  </button>
                )}
                {canDelete && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    style={{ flex: 1, color: "var(--danger)", borderColor: "#fecaca" }}
                    disabled={busy}
                    onClick={() => void handleDeleteFolder(selectedFolder)}
                  >
                    删除目录
                  </button>
                )}
              </div>
            )}

          {loadingTree ? (
            <p className="muted">加载目录中...</p>
          ) : (
            <div className="folder-tree-scroll">
              {visibleFolders.map(({ node, depth, hasChildren }) => {
                const isExpanded = expandedIds.has(node.id);
                const isSearchHit = Boolean(activeSearch && searchHighlights.matched.has(node.id));
                const hitCount = searchHighlights.counts.get(node.id) ?? 0;
                const isActive = node.id === selectedFolderId && !activeSearch;
                return (
                  <div
                    key={node.id}
                    className={`folder-item ${isActive ? "active" : ""} ${isSearchHit ? "search-hit" : ""}`}
                    style={{ paddingLeft: 6 + depth * 14 }}
                    onClick={() => {
                      setActiveSearch("");
                      setSearchQ("");
                      setSelectedFolderId(node.id);
                      if (hasChildren && !isExpanded) {
                        toggleExpand(node.id);
                      }
                    }}
                  >
                    {hasChildren ? (
                      <button
                        type="button"
                        className="folder-toggle"
                        aria-label={isExpanded ? "收起" : "展开"}
                        onClick={(e) => {
                          e.stopPropagation();
                          toggleExpand(node.id);
                        }}
                      >
                        {isExpanded ? "▾" : "▸"}
                      </button>
                    ) : (
                      <span style={{ width: 18, flexShrink: 0 }} />
                    )}
                    <span>{node.folder_type === "STYLE_ROOT" ? "🏷️" : "📁"}</span>
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {node.name}
                    </span>
                    {isSearchHit && (
                      <span className="folder-hit-badge">{hitCount > 0 ? `${hitCount} 文件` : "匹配"}</span>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </aside>

        {/* Right File List */}
        <section className="card files-panel">
          <div className="toolbar">
            <div>
              <strong>{activeSearch ? `搜索结果：「${activeSearch}」` : selectedFolder?.name || "文件列表"}</strong>
              {selectedFolder?.style_code && !activeSearch && (
                <span className="badge badge-info" style={{ marginLeft: 8 }}>
                  款号 {selectedFolder.style_code}
                </span>
              )}
            </div>

            <div className="actions-row">
              <form
                style={{ display: "flex", gap: 6 }}
                onSubmit={(e) => {
                  e.preventDefault();
                  setActiveSearch(searchQ.trim());
                }}
              >
                <input
                  className="input"
                  style={{ width: 200 }}
                  placeholder="按文件名或款号搜索..."
                  value={searchQ}
                  onChange={(e) => setSearchQ(e.target.value)}
                />
                <button type="submit" className="btn btn-sm">
                  搜索
                </button>
                {activeSearch && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      setSearchQ("");
                      setActiveSearch("");
                    }}
                  >
                    清除
                  </button>
                )}
              </form>

              {canUploadFile && selectedFolder && (
                <button
                  className="btn btn-sm btn-primary"
                  onClick={() => {
                    setUploadFileObj(null);
                    setUploadPrecheck(null);
                    setUploadTargetFolderId("");
                    setShowUpload(true);
                  }}
                >
                  上传文件（≤50MB）
                </button>
              )}
            </div>
          </div>

          <div className="table-wrap files-scroll">
            {loadingFiles ? (
              <p className="muted" style={{ padding: 16 }}>
                加载文件中...
              </p>
            ) : files.length === 0 ? (
              <p className="muted" style={{ padding: 24, textAlign: "center" }}>
                当前目录暂无文件。
              </p>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>文件名</th>
                    <th>版本</th>
                    <th>检出状态</th>
                    <th>创建时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {files.map((f) => {
                    const isLocked = f.lock_user_id !== null;
                    const lockedByMe = f.lock_user_id === user.id;
                    return (
                      <tr key={f.id}>
                        <td>
                          <strong>{f.filename}</strong>
                          {(activeSearch ||
                            selectedFolder?.folder_type === "STYLE_ROOT" ||
                            selectedFolder?.folder_type === "GENERAL") &&
                            folderNameById.get(f.folder_id) && (
                              <span
                                className="badge"
                                style={{
                                  marginLeft: 8,
                                  background: "#f1f5f9",
                                  color: "#475569",
                                  fontSize: 11,
                                }}
                              >
                                {folderNameById.get(f.folder_id)}
                              </span>
                            )}
                        </td>
                        <td>
                          <span className="badge badge-info">V{f.current_version_num}</span>
                        </td>
                        <td>
                          {!isLocked ? (
                            <span className="badge badge-success">未锁定</span>
                          ) : lockedByMe ? (
                            <span className="badge badge-warning">已检出（本人）</span>
                          ) : (
                            <span className="badge badge-danger" title={formatDateTime(f.locked_at)}>
                              已被他人检出
                            </span>
                          )}
                        </td>
                        <td className="muted">{formatDateTime(f.created_at)}</td>
                        <td>
                          <div className="actions-row">
                            {canDownload && (
                              <button className="btn btn-sm" onClick={() => void handleDownloadLatest(f)}>
                                下载
                              </button>
                            )}
                            {canViewHistory && (
                              <button className="btn btn-sm" onClick={() => setHistoryFile(f)}>
                                历史版本
                              </button>
                            )}
                            {f.extension === "xlsx" && f.current_version_id && canViewHistory && (
                              <button className="btn btn-sm" onClick={() => setQuickDiffFile(f)}>
                                修改记录
                              </button>
                            )}
                            {canUploadVersion && !isLocked && (
                              <button className="btn btn-sm btn-primary" disabled={busy} onClick={() => void handleCheckout(f)}>
                                检出修改
                              </button>
                            )}
                            {canUploadVersion && lockedByMe && (
                              <button
                                className="btn btn-sm btn-primary"
                                onClick={() => {
                                  setVersionTarget(f);
                                  setNewVersionSummary("");
                                  setNewVersionFile(null);
                                }}
                              >
                                上传新版
                              </button>
                            )}
                            {lockedByMe && (
                              <button className="btn btn-sm" disabled={busy} onClick={() => void handleCancelCheckout(f)}>
                                取消检出
                              </button>
                            )}
                            {isAdmin && isLocked && (
                              <button
                                className="btn btn-sm btn-danger"
                                onClick={() => {
                                  setForceUnlockTarget(f);
                                  setUnlockReason("");
                                }}
                              >
                                强制解锁
                              </button>
                            )}
                            {canRenameMove && !isLocked && (
                              <button
                                className="btn btn-sm"
                                onClick={() => {
                                  setRenameTarget(f);
                                  setRenameName(f.filename);
                                  setRenameFolderId(f.folder_id);
                                }}
                              >
                                重命名/移动
                              </button>
                            )}
                            {canDelete && !isLocked && (
                              <button className="btn btn-sm btn-danger" disabled={busy} onClick={() => void handleSoftDelete(f)}>
                                删除
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </section>
      </div>

      {/* Modal: New Style */}
      {showNewStyle && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>新建款号目录</h3>
            <p className="muted">系统将自动生成 工序表、工艺单、其他资料 三个标准子目录（款号中的英文字母会自动转为大写）。</p>
            <form onSubmit={handleCreateStyle}>
              <div className="form-field">
                <label>款号名称</label>
                <input
                  className="input"
                  placeholder="例如 SS27 DEMO-01、BRAND-A S5 001、秋冬 2026翻单-1"
                  value={styleCode}
                  onChange={(e) => setStyleCode(e.target.value)}
                />
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setShowNewStyle(false)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  创建
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: Rename Folder */}
      {renameFolderTarget && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>重命名目录</h3>
            <p className="muted">
              当前名称：<strong>{renameFolderTarget.name}</strong>
              {renameFolderTarget.folder_type === "STYLE_ROOT" && "（重命名款号目录会同步更新其下属子目录的款号标记）"}
            </p>
            <form onSubmit={handleRenameFolder}>
              <div className="form-field">
                <label>新目录名称</label>
                <input
                  className="input"
                  value={renameFolderName}
                  onChange={(e) => setRenameFolderName(e.target.value)}
                  placeholder="请输入新名称"
                />
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setRenameFolderTarget(null)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  保存
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: New Subfolder */}
      {showNewSubfolder && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>在「{selectedFolder?.name}」下新建子目录</h3>
            <form onSubmit={handleCreateSubfolder}>
              <div className="form-field">
                <label>文件夹名称</label>
                <input
                  className="input"
                  value={subfolderName}
                  onChange={(e) => setSubfolderName(e.target.value)}
                  placeholder="请输入目录名称"
                />
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setShowNewSubfolder(false)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  创建
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: First Upload */}
      {showUpload && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>上传文件至「{selectedFolder?.name}」</h3>
            <p className="muted">支持所有办公/IE 格式，单文件上限 50 MB。</p>
            <form onSubmit={handleUploadFile}>
              <div className="form-field">
                <label>选择文件</label>
                <input
                  type="file"
                  className="input"
                  onChange={(e) => {
                    const f = e.target.files?.[0] ?? null;
                    setUploadFileObj(f);
                    void runPrecheck(f, selectedFolderId || undefined, "upload");
                  }}
                />
              </div>
              {prechecking && <p className="muted">正在扫描 Excel 工作表...</p>}
              {needsManualSubfolderPick && selectedFolder && (
                <div className="form-field">
                  <label>请手动确认保存到的目标文件夹（不会自动强制归类）</label>
                  {suggestedStyleSubfolder && (
                    <div
                      className="alert alert-warning"
                      style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 8 }}
                    >
                      <span>
                        建议放入：<strong>{suggestedStyleSubfolder.name}</strong>（上传后点开款号目录和该子目录均可看到）
                      </span>
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => setUploadTargetFolderId(suggestedStyleSubfolder.id)}
                      >
                        采纳建议
                      </button>
                    </div>
                  )}
                  <select
                    className="select"
                    value={uploadTargetFolderId}
                    onChange={(e) => setUploadTargetFolderId(e.target.value)}
                  >
                    <option value="">-- 请选择要保存到的文件夹 --</option>
                    {selectedFolder.children.map((child) => (
                      <option key={child.id} value={child.id}>
                        {child.name}
                      </option>
                    ))}
                    <option value={selectedFolder.id}>{selectedFolder.name}（款号根目录）</option>
                  </select>
                </div>
              )}
              {uploadPrecheck && uploadPrecheck.has_candidates === true && (
                <div className="form-field">
                  <label>确认正式「车间」工作表（排除车间初稿/系统修改记录）</label>
                  <select
                    className="select"
                    value={uploadSheet}
                    onChange={(e) => setUploadSheet(e.target.value)}
                  >
                    {uploadPrecheck.candidates.map((c) => (
                      <option key={c.sheet_name} value={c.sheet_name}>
                        {c.sheet_name}
                        {c.sheet_name === uploadPrecheck.recommended_sheet_name ? "（推荐）" : ""}
                      </option>
                    ))}
                  </select>
                  {uploadPrecheck.candidates.find((c) => c.sheet_name === uploadSheet)?.warning && (
                    <div className="alert alert-warning" style={{ marginTop: 8, marginBottom: 0 }}>
                      {uploadPrecheck.candidates.find((c) => c.sheet_name === uploadSheet)?.warning}
                    </div>
                  )}
                </div>
              )}
              {uploadPrecheck && uploadPrecheck.has_candidates === false && (
                <div className="alert alert-warning">
                  <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={uploadPlainConfirm}
                      onChange={(e) => setUploadPlainConfirm(e.target.checked)}
                    />
                    未检测到合法「车间」工作表，确认按普通 .xlsx 文件保存（不启用工序 Diff 与 SQL 入库）
                  </label>
                </div>
              )}
              {uploadPrecheck && uploadPrecheck.parse_status === "FAILED_MANUAL" && (
                <div className="alert alert-warning">
                  {uploadPrecheck.parse_message || "工作簿无法安全解析，上传后将保留原始文件并提示人工核对。"}
                </div>
              )}
              <div className="form-field">
                <label>本次修改说明</label>
                <input
                  className="input"
                  value={uploadSummary}
                  onChange={(e) => setUploadSummary(e.target.value)}
                />
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setShowUpload(false)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  {busy ? "上传中..." : "上传 V1"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: Upload New Version */}
      {versionTarget && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>上传新版本：{versionTarget.filename}</h3>
            <p className="muted">单文件上限 50 MB，上传成功后自动释放检出锁定。</p>
            <form onSubmit={handleUploadNewVersion}>
              <div className="form-field">
                <label>选择新版本文件</label>
                <input
                  type="file"
                  className="input"
                  onChange={(e) => {
                    const f = e.target.files?.[0] ?? null;
                    setNewVersionFile(f);
                    void runPrecheck(f, versionTarget.folder_id, "version");
                  }}
                />
              </div>
              {prechecking && <p className="muted">正在扫描 Excel 工作表...</p>}
              {needsManualSubfolderPick && selectedFolder && (
                <div className="form-field">
                  <label>请手动确认保存到的目标文件夹（不会自动强制归类）</label>
                  {suggestedStyleSubfolder && (
                    <div
                      className="alert alert-warning"
                      style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 8 }}
                    >
                      <span>
                        建议放入：<strong>{suggestedStyleSubfolder.name}</strong>（上传后点开款号目录和该子目录均可看到）
                      </span>
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => setUploadTargetFolderId(suggestedStyleSubfolder.id)}
                      >
                        采纳建议
                      </button>
                    </div>
                  )}
                  <select
                    className="select"
                    value={uploadTargetFolderId}
                    onChange={(e) => setUploadTargetFolderId(e.target.value)}
                  >
                    <option value="">-- 请选择要保存到的文件夹 --</option>
                    {selectedFolder.children.map((child) => (
                      <option key={child.id} value={child.id}>
                        {child.name}
                      </option>
                    ))}
                    <option value={selectedFolder.id}>{selectedFolder.name}（款号根目录）</option>
                  </select>
                </div>
              )}
              {versionPrecheck && versionPrecheck.has_candidates === true && (
                <div className="form-field">
                  <label>确认正式「车间」工作表</label>
                  <select
                    className="select"
                    value={versionSheet}
                    onChange={(e) => setVersionSheet(e.target.value)}
                  >
                    {versionPrecheck.candidates.map((c) => (
                      <option key={c.sheet_name} value={c.sheet_name}>
                        {c.sheet_name}
                        {c.sheet_name === versionPrecheck.recommended_sheet_name ? "（推荐）" : ""}
                      </option>
                    ))}
                  </select>
                  {versionPrecheck.candidates.find((c) => c.sheet_name === versionSheet)?.warning && (
                    <div className="alert alert-warning" style={{ marginTop: 8, marginBottom: 0 }}>
                      {versionPrecheck.candidates.find((c) => c.sheet_name === versionSheet)?.warning}
                    </div>
                  )}
                </div>
              )}
              {versionPrecheck && versionPrecheck.has_candidates === false && (
                <div className="alert alert-warning">
                  <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={versionPlainConfirm}
                      onChange={(e) => setVersionPlainConfirm(e.target.checked)}
                    />
                    未检测到合法「车间」工作表，确认按普通 .xlsx 文件保存（不启用工序 Diff 与 SQL 入库）
                  </label>
                </div>
              )}
              {versionPrecheck && versionPrecheck.parse_status === "FAILED_MANUAL" && (
                <div className="alert alert-warning">
                  {versionPrecheck.parse_message || "工作簿无法安全解析，发布后将保留原始文件并保留旧版有效工序数据。"}
                </div>
              )}
              <div className="form-field">
                <label>本次修改说明（必填）</label>
                <textarea
                  className="textarea"
                  rows={3}
                  placeholder="请简述本次修改原因或变更内容"
                  value={newVersionSummary}
                  onChange={(e) => setNewVersionSummary(e.target.value)}
                />
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setVersionTarget(null)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  {busy ? "发布中..." : "发布新版本"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: Force Unlock */}
      {forceUnlockTarget && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>管理员强制解锁：{forceUnlockTarget.filename}</h3>
            <p className="muted">强制解锁操作将记入系统审计日志。</p>
            <form onSubmit={handleForceUnlock}>
              <div className="form-field">
                <label>解锁原因（必填）</label>
                <input
                  className="input"
                  placeholder="例如：检出人请假，紧急需要更新工序表"
                  value={unlockReason}
                  onChange={(e) => setUnlockReason(e.target.value)}
                />
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setForceUnlockTarget(null)}>
                  取消
                </button>
                <button type="submit" className="btn btn-danger" disabled={busy}>
                  确认强制解锁
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal: Rename / Move */}
      {renameTarget && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <h3 style={{ marginTop: 0 }}>重命名 / 移动文件</h3>
            <form onSubmit={handleRenameMove}>
              <div className="form-field">
                <label>文件名</label>
                <input
                  className="input"
                  value={renameName}
                  onChange={(e) => setRenameName(e.target.value)}
                />
              </div>
              <div className="form-field">
                <label>目标目录</label>
                <select
                  className="select"
                  value={renameFolderId}
                  onChange={(e) => setRenameFolderId(e.target.value)}
                >
                  {flatFolders.map(({ node, depth }) => (
                    <option key={node.id} value={node.id}>
                      {"\u00A0".repeat(depth * 4)}
                      {node.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="actions-row" style={{ justifyContent: "flex-end" }}>
                <button type="button" className="btn" onClick={() => setRenameTarget(null)}>
                  取消
                </button>
                <button type="submit" className="btn btn-primary" disabled={busy}>
                  保存
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Drawer: Version History */}
      {historyFile && (
        <VersionDrawer
          file={historyFile}
          permissions={permissions}
          isAdmin={isAdmin}
          onClose={() => setHistoryFile(null)}
          onRestored={() => void refreshFiles()}
        />
      )}

      {/* Modal: Quick Excel Diff */}
      {quickDiffFile && quickDiffFile.current_version_id && (
        <DiffModal
          file={quickDiffFile}
          versionId={quickDiffFile.current_version_id}
          versionNum={quickDiffFile.current_version_num}
          permissions={permissions}
          isAdmin={isAdmin}
          onClose={() => setQuickDiffFile(null)}
        />
      )}
    </div>
  );
}
