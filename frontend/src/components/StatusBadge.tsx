import type { AttendanceStatus, PortalSyncState } from "../lib/types";
import { statusLabel } from "../lib/format";

export function StatusBadge({ status }: { status: AttendanceStatus }) {
  const styles: Record<AttendanceStatus, string> = {
    above: "bg-success-container text-on-success-container",
    at_target: "bg-warning-container text-on-warning-container",
    below: "bg-error-container text-on-error-container",
    unavailable: "bg-surface-container-high text-on-surface-variant",
  };
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold leading-4 ${styles[status]}`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
      {statusLabel(status)}
    </span>
  );
}

export function PortalStatusBadge({ state }: { state: PortalSyncState }) {
  const map: Record<PortalSyncState, { label: string; cls: string }> = {
    CONNECTED: { label: "Connected", cls: "bg-success-container text-on-success-container" },
    SYNCING: { label: "Syncing", cls: "bg-warning-container text-on-warning-container" },
    SYNC_FAILED: { label: "Sync failed", cls: "bg-error-container text-on-error-container" },
    RECONNECT_REQUIRED: {
      label: "Reconnect required",
      cls: "bg-error-container text-on-error-container",
    },
    NOT_CONNECTED: {
      label: "Not connected",
      cls: "bg-surface-container-high text-on-surface-variant",
    },
  };
  const info = map[state] ?? map.NOT_CONNECTED;
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold leading-4 ${info.cls}`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
      {info.label}
    </span>
  );
}
