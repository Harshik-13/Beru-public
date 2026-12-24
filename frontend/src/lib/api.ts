import type {
  AssistantAskResponse,
  AuthMe,
  CalculateRequest,
  CalculateResponse,
  DashboardResponse,
  DialogueState,
  PortalConnectResponse,
  PortalStatusResponse,
  SaveSubjectAliasResponse,
  SubjectAttendance,
  SuggestNamesResponse,
} from "./types";

// CSRF token stays strictly in JS memory (never localStorage / sessionStorage).
let inMemoryCsrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  inMemoryCsrfToken = token;
}

export class ApiError extends Error {
  status: number;
  errorCode: string;

  constructor(status: number, errorCode: string, message: string) {
    super(message);
    this.status = status;
    this.errorCode = errorCode;
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  requireCsrf = false,
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (requireCsrf && inMemoryCsrfToken) {
    headers.set("X-CSRF-Token", inMemoryCsrfToken);
  }

  const res = await fetch(path, {
    ...options,
    headers,
    credentials: "include",
    cache: "no-store",
  });

  if (!res.ok) {
    let errorCode = "REQUEST_FAILED";
    let message = `Request failed (${res.status})`;
    try {
      const payload = (await res.json()) as {
        detail?: { error_code?: string; message?: string } | string;
      };
      if (typeof payload.detail === "string") {
        message = payload.detail;
      } else if (payload.detail && typeof payload.detail === "object") {
        errorCode = payload.detail.error_code ?? errorCode;
        message = payload.detail.message ?? errorCode;
      }
    } catch {
      // Keep generic message
    }
    throw new ApiError(res.status, errorCode, message);
  }

  return (await res.json()) as T;
}

export const api = {
  getMe: async (): Promise<AuthMe> => {
    const me = await request<AuthMe>("/api/v1/auth/me");
    setCsrfToken(me.csrf_token);
    return me;
  },
  logout: async (): Promise<void> => {
    await request<{ ok: boolean }>("/api/v1/auth/logout", { method: "POST" }, true);
    setCsrfToken(null);
  },
  getDashboard: (): Promise<DashboardResponse> =>
    request<DashboardResponse>("/api/v1/attendance/dashboard"),
  getSubject: (code: string): Promise<SubjectAttendance> =>
    request<SubjectAttendance>(`/api/v1/attendance/subjects/${encodeURIComponent(code)}`),
  saveSubjectAlias: (
    subjectCode: string,
    display_name: string,
  ): Promise<SaveSubjectAliasResponse> =>
    request<SaveSubjectAliasResponse>(
      `/api/v1/attendance/subjects/${encodeURIComponent(subjectCode)}/alias`,
      { method: "PUT", body: JSON.stringify({ display_name }) },
      true,
    ),
  suggestSubjectNames: (): Promise<SuggestNamesResponse> =>
    request<SuggestNamesResponse>(
      "/api/v1/attendance/subjects/suggest-names",
      { method: "POST" },
      true,
    ),
  calculate: (body: CalculateRequest): Promise<CalculateResponse> =>
    request<CalculateResponse>(
      "/api/v1/attendance/calculate",
      { method: "POST", body: JSON.stringify(body) },
      true,
    ),
  updateTarget: (target_percentage: number): Promise<{ target_percentage: number }> =>
    request<{ target_percentage: number }>(
      "/api/v1/attendance/target",
      { method: "PUT", body: JSON.stringify({ target_percentage }) },
      true,
    ),
  getPortalStatus: (): Promise<PortalStatusResponse> =>
    request<PortalStatusResponse>("/api/v1/portal/status"),
  connectPortal: (roll_number: string, password: string): Promise<PortalConnectResponse> =>
    request<PortalConnectResponse>(
      "/api/v1/portal/connect",
      { method: "POST", body: JSON.stringify({ roll_number, password }) },
      true,
    ),
  syncPortal: (): Promise<{ message: string; subject_count?: number; overall_percentage?: number }> =>
    request(
      "/api/v1/portal/sync",
      { method: "POST" },
      true,
    ),
  disconnectPortal: (): Promise<{ state: string }> =>
    request<{ state: string }>("/api/v1/portal/disconnect", { method: "POST" }, true),
  askAssistant: (question: string, state?: DialogueState | null): Promise<AssistantAskResponse> =>
    request<AssistantAskResponse>(
      "/api/v1/assistant/ask",
      { method: "POST", body: JSON.stringify(state ? { question, state } : { question }) },
      true,
    ),
};
