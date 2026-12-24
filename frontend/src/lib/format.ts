import type { AttendanceStatus } from "./types";

export function formatRelativeTime(iso: string | null): string {
  if (!iso) return "Never synced";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "Unknown";
  const diffMin = Math.floor((Date.now() - ts) / 60000);
  if (diffMin < 1) return "Synced just now";
  if (diffMin < 60) return `Synced ${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `Synced ${diffHr}h ago`;
  const diffDays = Math.floor(diffHr / 24);
  return `Synced ${diffDays}d ago`;
}

export function statusLabel(status: AttendanceStatus): string {
  switch (status) {
    case "above":
      return "Above target";
    case "at_target":
      return "At target";
    case "below":
      return "Below target";
    default:
      return "Unavailable";
  }
}

export function formatPct(val: number): string {
  return `${val.toFixed(val % 1 === 0 ? 1 : 2)}%`;
}
