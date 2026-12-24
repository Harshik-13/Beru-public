import type { AttendanceStatus } from "../lib/types";

interface ProgressBarProps {
  percentage: number;
  target: number;
  status: AttendanceStatus;
  heightClass?: string;
  label?: string;
}

export function ProgressBar({
  percentage,
  target,
  status,
  heightClass = "h-2",
  label = "Attendance progress",
}: ProgressBarProps) {
  const clampedPct = Math.max(0, Math.min(100, percentage));
  const clampedTarget = Math.max(0, Math.min(100, target));
  const fillClass =
    status === "below"
      ? "bg-error"
      : status === "at_target"
        ? "bg-warning"
        : status === "above"
          ? "bg-secondary"
          : "bg-outline-variant";

  return (
    <div
      className={`relative w-full overflow-hidden rounded-[4px] bg-surface-container-high ${heightClass}`}
      role="progressbar"
      aria-label={label}
      aria-valuenow={Math.round(clampedPct)}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <div
        className={`h-full rounded-[4px] transition-all duration-200 ${fillClass}`}
        style={{ width: `${clampedPct}%` }}
      />
      <div
        className="absolute top-0 bottom-0 w-0.5 bg-on-surface/70"
        style={{ left: `${clampedTarget}%` }}
        title={`Target: ${target}%`}
      />
    </div>
  );
}
