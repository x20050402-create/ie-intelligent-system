import type {
  AiMode,
  AiQueryResponse,
  AuditPage,
  DiffItemData,
  FileData,
  FolderNode,
  LoginResponse,
  MeResponse,
  PermissionsMap,
  PrecheckResult,
  SessionState,
  UploadResult,
  UserCreated,
  UserWithPermissions,
  VersionData,
  VersionDiff,
  VersionResult,
} from "./types";

export const MAX_UPLOAD_BYTES = 52_428_800; // 50 MiB
const SESSION_KEY = "ie_system_session_v1";

export class ApiClientError extends Error {
  status: number;
  code: string;
  detail: unknown;

  constructor(status: number, code: string, message: string, detail: unknown = null) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

export function loadSession(): SessionState | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(SESSION_KEY);
    return raw ? (JSON.parse(raw) as SessionState) : null;
  } catch {
    return null;
  }
}

export function saveSession(session: SessionState | null): void {
  if (typeof window === "undefined") return;
  if (session === null) {
    window.sessionStorage.removeItem(SESSION_KEY);
  } else {
    window.sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
  }
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

async function parseError(res: Response): Promise<ApiClientError> {
  try {
    const body = (await res.json()) as { code?: string; message?: string; detail?: unknown };
    return new ApiClientError(
      res.status,
      body.code || "HTTP_ERROR",
      body.message || `请求失败 (${res.status})`,
      body.detail ?? null,
    );
  } catch {
    return new ApiClientError(res.status, "HTTP_ERROR", `请求失败 (${res.status})`);
  }
}

let refreshInFlight: Promise<string | null> | null = null;

async function tryRefreshAccessToken(): Promise<string | null> {
  const session = loadSession();
  if (!session?.refreshToken) return null;
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const res = await fetch("/api/v1/auth/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: session.refreshToken }),
        });
        if (!res.ok) {
          saveSession(null);
          return null;
        }
        const data = (await res.json()) as { access_token: string };
        saveSession({ ...session, accessToken: data.access_token });
        return data.access_token;
      } catch {
        return null;
      } finally {
        refreshInFlight = null;
      }
    })();
  }
  return refreshInFlight;
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  { auth = true, retryOn401 = true }: { auth?: boolean; retryOn401?: boolean } = {},
): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (auth) {
    const session = loadSession();
    if (session?.accessToken) {
      headers.set("Authorization", `Bearer ${session.accessToken}`);
    }
  }
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`/api/v1${path}`, { ...options, headers });
  if (res.status === 401 && auth && retryOn401) {
    const newAccess = await tryRefreshAccessToken();
    if (newAccess) {
      headers.set("Authorization", `Bearer ${newAccess}`);
      const retryRes = await fetch(`/api/v1${path}`, { ...options, headers });
      if (!retryRes.ok) throw await parseError(retryRes);
      if (retryRes.status === 204) return undefined as T;
      return (await retryRes.json()) as T;
    }
  }

  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  // Auth
  login(username: string, password: string): Promise<LoginResponse> {
    return request<LoginResponse>(
      "/auth/login",
      { method: "POST", body: JSON.stringify({ username, password }) },
      { auth: false, retryOn401: false },
    );
  },
  me(): Promise<MeResponse> {
    return request<MeResponse>("/auth/me");
  },
  changePassword(currentPassword: string, newPassword: string): Promise<void> {
    return request<void>("/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
  },
  logout(): Promise<void> {
    return request<void>("/auth/logout", { method: "POST" }, { retryOn401: false });
  },

  // Users (Admin)
  listUsers(): Promise<UserWithPermissions[]> {
    return request<UserWithPermissions[]>("/users");
  },
  createUser(username: string, realName: string): Promise<UserCreated> {
    return request<UserCreated>("/users", {
      method: "POST",
      body: JSON.stringify({ username, real_name: realName }),
    });
  },
  updatePermissions(userId: string, permissions: Partial<PermissionsMap>): Promise<PermissionsMap> {
    return request<PermissionsMap>(`/users/${userId}/permissions`, {
      method: "PATCH",
      body: JSON.stringify(permissions),
    });
  },
  resetUserPassword(userId: string): Promise<{ temporary_password: string }> {
    return request<{ temporary_password: string }>(`/users/${userId}/reset-password`, {
      method: "POST",
    });
  },

  // Folders
  getFolderTree(): Promise<FolderNode> {
    return request<FolderNode>("/folders/tree");
  },
  createStyleFolder(styleCode: string): Promise<FolderNode> {
    return request<FolderNode>("/folders/styles", {
      method: "POST",
      body: JSON.stringify({ style_code: styleCode }),
    });
  },
  createSubfolder(parentId: string, name: string): Promise<FolderNode> {
    return request<FolderNode>("/folders", {
      method: "POST",
      body: JSON.stringify({ parent_id: parentId, name }),
    });
  },
  renameFolder(folderId: string, name: string): Promise<FolderNode> {
    return request<FolderNode>(`/folders/${folderId}`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    });
  },
  deleteFolder(folderId: string): Promise<void> {
    return request<void>(`/folders/${folderId}`, { method: "DELETE" });
  },

  // Files & Versions
  listFiles(params: { folderId?: string; q?: string }): Promise<FileData[]> {
    const qs = new URLSearchParams();
    if (params.folderId) qs.set("folder_id", params.folderId);
    if (params.q?.trim()) qs.set("q", params.q.trim());
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<FileData[]>(`/files${suffix}`);
  },
  uploadFile(
    folderId: string,
    file: File,
    changeSummary: string,
    opts?: { selectedSheetName?: string | null; confirmPlainXlsx?: boolean },
  ): Promise<UploadResult> {
    const form = new FormData();
    form.append("folder_id", folderId);
    form.append("file", file);
    form.append("change_summary", changeSummary);
    if (opts?.selectedSheetName) form.append("selected_sheet_name", opts.selectedSheetName);
    if (opts?.confirmPlainXlsx) form.append("confirm_plain_xlsx", "true");
    return request<UploadResult>("/files/upload", { method: "POST", body: form });
  },
  checkoutFile(fileId: string): Promise<FileData> {
    return request<FileData>(`/files/${fileId}/checkout`, { method: "POST" });
  },
  cancelCheckout(fileId: string): Promise<FileData> {
    return request<FileData>(`/files/${fileId}/cancel-checkout`, { method: "POST" });
  },
  forceUnlock(fileId: string, reason: string): Promise<FileData> {
    return request<FileData>(`/files/${fileId}/force-unlock`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
  },
  uploadVersion(
    fileId: string,
    file: File,
    changeSummary: string,
    opts?: { selectedSheetName?: string | null; confirmPlainXlsx?: boolean },
  ): Promise<VersionResult> {
    const form = new FormData();
    form.append("file", file);
    form.append("change_summary", changeSummary);
    if (opts?.selectedSheetName) form.append("selected_sheet_name", opts.selectedSheetName);
    if (opts?.confirmPlainXlsx) form.append("confirm_plain_xlsx", "true");
    return request<VersionResult>(`/files/${fileId}/versions`, { method: "POST", body: form });
  },
  precheckExcel(file: File, folderId?: string): Promise<PrecheckResult> {
    const form = new FormData();
    form.append("file", file);
    if (folderId) form.append("folder_id", folderId);
    return request<PrecheckResult>("/excel/precheck", { method: "POST", body: form });
  },
  getVersionDiff(fileId: string, versionId: string): Promise<VersionDiff> {
    return request<VersionDiff>(`/files/${fileId}/versions/${versionId}/diff`);
  },
  patchDiffItem(
    itemId: string,
    body: { reason?: string | null; action?: "CONFIRM" | "REJECT" },
  ): Promise<DiffItemData[]> {
    return request<DiffItemData[]>(`/excel/diff-items/${itemId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },
  async exportWithChangelog(fileId: string, versionId: string, fallbackName: string): Promise<void> {
    const session = loadSession();
    const headers = new Headers();
    if (session?.accessToken) {
      headers.set("Authorization", `Bearer ${session.accessToken}`);
    }
    let res = await fetch(`/api/v1/files/${fileId}/versions/${versionId}/export-with-changelog`, { headers });
    if (res.status === 401) {
      const newAccess = await tryRefreshAccessToken();
      if (newAccess) {
        headers.set("Authorization", `Bearer ${newAccess}`);
        res = await fetch(`/api/v1/files/${fileId}/versions/${versionId}/export-with-changelog`, { headers });
      }
    }
    if (!res.ok) throw await parseError(res);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fallbackName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
  listVersions(fileId: string): Promise<VersionData[]> {
    return request<VersionData[]>(`/files/${fileId}/versions`);
  },
  restoreVersion(fileId: string, versionId: string): Promise<VersionData> {
    return request<VersionData>(`/files/${fileId}/versions/${versionId}/restore`, { method: "POST" });
  },
  async downloadVersion(fileId: string, versionId: string, fallbackName: string): Promise<void> {
    const session = loadSession();
    const headers = new Headers();
    if (session?.accessToken) {
      headers.set("Authorization", `Bearer ${session.accessToken}`);
    }
    let res = await fetch(`/api/v1/files/${fileId}/versions/${versionId}/download`, { headers });
    if (res.status === 401) {
      const newAccess = await tryRefreshAccessToken();
      if (newAccess) {
        headers.set("Authorization", `Bearer ${newAccess}`);
        res = await fetch(`/api/v1/files/${fileId}/versions/${versionId}/download`, { headers });
      }
    }
    if (!res.ok) throw await parseError(res);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fallbackName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
  patchFile(fileId: string, body: { filename?: string; folder_id?: string }): Promise<FileData> {
    return request<FileData>(`/files/${fileId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
  },
  softDeleteFile(fileId: string): Promise<void> {
    return request<void>(`/files/${fileId}`, { method: "DELETE" });
  },

  // Recycle Bin
  listRecycleBin(): Promise<FileData[]> {
    return request<FileData[]>("/recycle-bin");
  },
  restoreDeletedFile(fileId: string): Promise<FileData> {
    return request<FileData>(`/recycle-bin/${fileId}/restore`, { method: "POST" });
  },
  permanentDeleteFile(fileId: string): Promise<void> {
    return request<void>(`/recycle-bin/${fileId}/permanent`, {
      method: "DELETE",
      body: JSON.stringify({ confirm: true }),
    });
  },

  // Audit Logs
  listAuditLogs(opts: {
    page?: number;
    pageSize?: number;
    action?: string;
    category?: "ALL" | "IMPORTANT" | "AUTH";
    userId?: string;
    days?: number;
    q?: string;
  } = {}): Promise<AuditPage> {
    const qs = new URLSearchParams({
      page: String(opts.page ?? 1),
      page_size: String(opts.pageSize ?? 20),
    });
    if (opts.action) qs.set("action", opts.action);
    if (opts.category && !opts.action) qs.set("category", opts.category);
    if (opts.userId) qs.set("user_id", opts.userId);
    if (opts.days) qs.set("days", String(opts.days));
    if (opts.q?.trim()) qs.set("q", opts.q.trim());
    return request<AuditPage>(`/audit-logs?${qs.toString()}`);
  },

  // AI Query (NL2SQL + RAG + Hybrid)
  queryAi(question: string, mode: AiMode): Promise<AiQueryResponse> {
    return request<AiQueryResponse>("/ai/query", {
      method: "POST",
      body: JSON.stringify({ question, mode }),
    });
  },
};
