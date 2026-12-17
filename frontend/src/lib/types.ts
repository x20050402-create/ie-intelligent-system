export type PermissionKey =
  | "can_view_file"
  | "can_download_file"
  | "can_upload_file"
  | "can_upload_version"
  | "can_create_folder"
  | "can_rename_move"
  | "can_delete_file"
  | "can_view_history"
  | "can_restore_version"
  | "can_query_ai";

export const PERMISSION_LIST: { key: PermissionKey; label: string }[] = [
  { key: "can_view_file", label: "查看文件" },
  { key: "can_download_file", label: "下载文件" },
  { key: "can_upload_file", label: "上传文件" },
  { key: "can_upload_version", label: "上传新版本/检出" },
  { key: "can_create_folder", label: "新建款号/目录" },
  { key: "can_rename_move", label: "重命名/移动" },
  { key: "can_delete_file", label: "删除/回收站恢复" },
  { key: "can_view_history", label: "查看历史版本" },
  { key: "can_restore_version", label: "恢复历史版本" },
  { key: "can_query_ai", label: "AI 只读查询" },
];

export type PermissionsMap = Record<PermissionKey, boolean>;

export interface UserView {
  id: string;
  username: string;
  real_name: string;
  is_admin: boolean;
  is_active: boolean;
  must_change_password: boolean;
  department_id: string;
}

export interface UserWithPermissions extends UserView {
  permissions: PermissionsMap;
}

export interface UserCreated extends UserWithPermissions {
  temporary_password: string;
}

export interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  user: UserView;
  permissions: PermissionsMap;
  must_change_password: boolean;
}

export interface MeResponse {
  user: UserView;
  permissions: PermissionsMap;
  must_change_password: boolean;
}

export interface FolderNode {
  id: string;
  parent_id: string | null;
  name: string;
  folder_type: "ROOT" | "STYLE_ROOT" | "SUBFOLDER" | "GENERAL" | string;
  style_code: string | null;
  children: FolderNode[];
}

export interface FileData {
  id: string;
  folder_id: string;
  filename: string;
  extension: string;
  current_version_id: string | null;
  current_version_num: number;
  lock_user_id: string | null;
  locked_from_version_id: string | null;
  locked_at: string | null;
  is_deleted: boolean;
  deleted_at: string | null;
  deleted_by: string | null;
  purge_after: string | null;
  created_by: string | null;
  created_at: string;
}

export interface VersionData {
  id: string;
  file_id: string;
  version_num: number;
  based_on_version_id: string | null;
  file_size: number;
  sha256_hash: string;
  change_summary: string;
  selected_sheet_name: string | null;
  uploaded_by: string;
  created_at: string;
}

export interface AuditEntry {
  id: string;
  user_id: string | null;
  actor_username?: string | null;
  actor_real_name?: string | null;
  action: string;
  resource_type: string | null;
  resource_id: string | null;
  detail: Record<string, unknown>;
  ip_address: string | null;
  created_at: string;
}

export interface AuditPage {
  items: AuditEntry[];
  page: number;
  page_size: number;
  total: number;
}

export interface SessionState {
  accessToken: string;
  refreshToken: string;
  user: UserView;
  permissions: PermissionsMap;
  mustChangePassword: boolean;
}

export type ParseStatus = "SUCCESS" | "FAILED_MANUAL";

export interface SheetCandidate {
  sheet_name: string;
  customer_style_code: string | null;
  warning: string | null;
  parse_status: ParseStatus;
}

export interface PrecheckResult {
  has_candidates: boolean | null;
  candidates: SheetCandidate[];
  recommended_sheet_name: string | null;
  expected_style_code: string | null;
  warning: string | null;
  parse_status: ParseStatus;
  parse_message: string | null;
}

export interface UploadResult extends FileData {
  parse_status?: ParseStatus | null;
  parse_message?: string | null;
}

export interface VersionResult extends VersionData {
  parse_status?: ParseStatus | null;
  parse_message?: string | null;
}

export interface DiffItemData {
  id: string;
  batch_id: string;
  row_index: number;
  op_no: string | null;
  part_name: string | null;
  work_type: string | null;
  op_name: string | null;
  field_name: string;
  change_type: "ADD" | "MODIFY" | "DELETE" | "SUSPECT_OP_NO_CHANGE" | "MANUAL_CHECK" | string;
  old_value: string | null;
  new_value: string | null;
  reason: string | null;
  is_confirmed: boolean;
  updated_by: string | null;
  updated_at: string | null;
}

export interface DiffBatchData {
  id: string;
  file_id: string;
  from_version_id: string | null;
  to_version_id: string;
  sheet_name: string;
  workshop_gtm_before: string | number | null;
  workshop_gtm_after: string | number | null;
  total_gtm_before: string | number | null;
  total_gtm_after: string | number | null;
  needs_manual_confirm_count: number;
  parse_status: ParseStatus;
  parse_message: string | null;
  created_at: string;
}

export interface VersionDiff {
  batch: DiffBatchData | null;
  items: DiffItemData[];
}

export type AiMode = "AUTO" | "SQL" | "RAG" | "HYBRID";
export type AiRoute = "SQL" | "RAG" | "HYBRID";

export interface SqlSource {
  file_id: string;
  version_id: string;
  style_folder_code: string;
  filename: string;
  version_num: number;
}

export interface RagCitation {
  file_id: string;
  version_id: string;
  filename: string;
  version_num: number;
  page_number: number | null;
  section_title: string | null;
  snippet: string;
}

export interface IndexWarning {
  file_id: string;
  version_id: string;
  filename: string;
  version_num: number;
  index_status: "FAILED_MANUAL" | "PENDING" | "PROCESSING" | "FAILED";
}

export interface AiQueryResponse {
  answer: string;
  route_used: AiRoute;
  sql_executed: string | null;
  sql_rows: Record<string, unknown>[];
  sql_sources: SqlSource[];
  rag_citations: RagCitation[];
  index_warnings: IndexWarning[];
}
