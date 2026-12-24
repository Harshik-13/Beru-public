export type AttendanceStatus = "above" | "at_target" | "below" | "unavailable";

export type PortalSyncState =
  | "NOT_CONNECTED"
  | "SYNCING"
  | "CONNECTED"
  | "SYNC_FAILED"
  | "RECONNECT_REQUIRED";

export interface AuthMe {
  display_name: string;
  email_masked: string;
  attendance_target: number;
  csrf_token: string;
}

export interface SyncInfo {
  state: PortalSyncState;
  last_successful_sync_at: string | null;
  is_stale: boolean;
  binding_trust_level: string | null;
  last_error_code: string | null;
}

export type SubjectNameSource = "confirmed" | "catalog" | "portal" | "code";

export interface SubjectAttendance {
  subject_code: string;
  subject_name: string;
  name_source?: SubjectNameSource;
  attended: number;
  conducted: number;
  percentage: number;
  target_percentage: number;
  status: AttendanceStatus;
  safe_bunks: number;
  classes_needed: number | null;
  achievable: boolean;
  monthly_attended: number | null;
  monthly_conducted: number | null;
  monthly_period: string | null;
  monthly_percentage: number | null;
}

export interface OverallAttendance {
  attended: number;
  conducted: number;
  percentage: number;
  target_percentage: number;
  difference: number;
  gap_percentage: number;
  status: AttendanceStatus;
  safe_bunks: number;
  classes_needed: number | null;
  achievable: boolean;
  captured_at: string | null;
  semester_id: string | null;
  legacy_snapshot_reconciled: boolean;
}

export interface DashboardResponse {
  available: boolean;
  target_percentage: number;
  overall: OverallAttendance | null;
  subjects: SubjectAttendance[];
  sync: SyncInfo;
}

export interface PortalStatusResponse {
  state: PortalSyncState;
  last_successful_sync_at: string | null;
  is_stale: boolean;
  binding_trust_level: string | null;
  last_error_code: string | null;
  verified_identity_configured: boolean;
}

export interface PortalConnectResponse {
  state: PortalSyncState;
  binding_trust_level: string;
  initial_sync_succeeded: boolean;
  subject_count: number | null;
  overall_percentage: number | null;
  message: string;
}

export interface CalculateRequest {
  mode: "bunk" | "recovery" | "what_if";
  subject_code?: string;
  attended?: number;
  conducted?: number;
  target_percentage?: number;
  future_attend?: number;
  future_miss?: number;
}

export interface CalculateResponse {
  mode: "bunk" | "recovery" | "what_if";
  label: string;
  attended: number;
  conducted: number;
  current_percentage: number;
  target_percentage: number;
  status?: AttendanceStatus;
  safe_bunks?: number;
  classes_needed?: number | null;
  achievable?: boolean;
  future_attend?: number;
  future_miss?: number;
  projected_attended?: number;
  projected_conducted?: number;
  projected_percentage?: number;
  delta?: number;
}

export interface AssistantToolResult {
  tool: string;
  output: Record<string, unknown>;
}

export interface DialogueState {
  pending_action?: "what_if" | "safe_bunks" | "required_classes" | "subject_lookup" | null;
  last_subject_code?: string | null;
  last_future_attend?: number | null;
  last_future_miss?: number | null;
  last_target_percentage?: number | null;
}

export interface AssistantAskResponse {
  available: boolean;
  answer: string;
  tools_used: string[];
  results: AssistantToolResult[];
  state?: DialogueState;
}

export interface SubjectNameSuggestion {
  subject_code: string;
  suggested_name: string;
  source: "catalog" | "llm_unverified";
}

export interface SuggestNamesResponse {
  suggestions: SubjectNameSuggestion[];
  llm_available: boolean;
}

export interface SaveSubjectAliasResponse {
  subject_code: string;
  subject_name: string;
  name_source: "confirmed";
}
