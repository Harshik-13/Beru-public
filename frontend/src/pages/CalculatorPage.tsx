import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Minus, Plus } from "lucide-react";
import { AppShell } from "../components/AppShell";
import { ProgressBar } from "../components/ProgressBar";
import { StatusBadge } from "../components/StatusBadge";
import { api, ApiError } from "../lib/api";
import { formatPct } from "../lib/format";
import type { CalculateResponse, DashboardResponse } from "../lib/types";

type CalcMode = "bunk" | "recovery" | "what_if";

const MODES: { id: CalcMode; label: string }[] = [
  { id: "bunk", label: "Safe bunks" },
  { id: "recovery", label: "Classes needed" },
  { id: "what_if", label: "What-if" },
];

export function CalculatorPage() {
  const [params] = useSearchParams();
  const initialSubject = params.get("subject") ?? "";

  const [dashboard, setDashboard] = useState<DashboardResponse | null>(null);
  const [dashboardError, setDashboardError] = useState<string | null>(null);
  const [mode, setMode] = useState<CalcMode>("bunk");
  const [subjectCode, setSubjectCode] = useState(initialSubject);
  const [target, setTarget] = useState(75);
  const targetTouched = useRef(false);
  const [futureAttend, setFutureAttend] = useState(0);
  const [futureMiss, setFutureMiss] = useState(0);
  const [result, setResult] = useState<CalculateResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const dash = await api.getDashboard();
        if (!active) return;
        setDashboard(dash);
        setDashboardError(null);
        if (!targetTouched.current) {
          setTarget(dash.target_percentage || 75);
        }
      } catch (err) {
        if (!active) return;
        setDashboardError(
          err instanceof ApiError ? err.message : "Could not load attendance data.",
        );
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!dashboard?.available) {
      setResult(null);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    setResult(null);

    void (async () => {
      try {
        const res = await api.calculate({
          mode,
          subject_code: subjectCode || undefined,
          target_percentage: target,
          future_attend: mode === "what_if" ? futureAttend : 0,
          future_miss: mode === "what_if" ? futureMiss : 0,
        });
        if (active) setResult(res);
      } catch (err) {
        if (active) {
          setError(err instanceof ApiError ? err.message : "Calculation failed.");
        }
      } finally {
        if (active) setLoading(false);
      }
    })();

    return () => {
      active = false;
    };
  }, [dashboard, mode, subjectCode, target, futureAttend, futureMiss]);

  return (
    <AppShell title="Calculator">
      <div className="space-y-4">
        {/* Mode Tabs */}
        <div
          role="tablist"
          aria-label="Calculator mode"
          className="grid grid-cols-3 gap-1 rounded-[8px] border border-outline-variant bg-surface-container-low p-1"
        >
          {MODES.map((m) => (
            <button
              key={m.id}
              type="button"
              role="tab"
              aria-selected={mode === m.id}
              onClick={() => setMode(m.id)}
              className={`rounded-[6px] px-2 py-2 text-xs font-semibold transition-colors duration-100 ${
                mode === m.id
                  ? "bg-surface-container-lowest text-primary border border-outline-variant"
                  : "text-on-surface-variant hover:text-on-surface"
              }`}
            >
              {m.label}
            </button>
          ))}
        </div>

        {/* Selectors */}
        <section className="space-y-3 rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
          <div>
            <label htmlFor="calc-subject" className="block text-xs font-semibold text-on-surface-variant">
              Subject
            </label>
            <select
              id="calc-subject"
              value={subjectCode}
              onChange={(e) => setSubjectCode(e.target.value)}
              className="mt-1 w-full rounded-[8px] border border-outline-variant bg-surface px-3 py-2 text-sm text-on-surface focus:border-primary focus:outline-none"
            >
              <option value="">Overall attendance</option>
              {dashboard?.subjects.map((s) => (
                <option key={s.subject_code} value={s.subject_code}>
                  {s.subject_name} ({s.subject_code})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="calc-target" className="block text-xs font-semibold text-on-surface-variant">
              Target percentage
            </label>
            <div className="mt-1 flex items-center gap-2">
              {[75, 80, 85, 90].map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => {
                    targetTouched.current = true;
                    setTarget(preset);
                  }}
                  className={`rounded-full border px-3 py-1 text-xs font-semibold transition-colors duration-100 ${
                    target === preset
                      ? "border-primary bg-surface-variant text-primary"
                      : "border-outline-variant bg-surface text-on-surface-variant hover:bg-surface-container"
                  }`}
                >
                  {preset}%
                </button>
              ))}
              <input
                id="calc-target"
                type="number"
                min={1}
                max={100}
                value={target}
                onChange={(e) => {
                  const v = Number(e.target.value);
                  if (!Number.isNaN(v) && v >= 1 && v <= 100) {
                    targetTouched.current = true;
                    setTarget(v);
                  }
                }}
                className="tabular-nums-mono ml-auto w-20 rounded-[8px] border border-outline-variant bg-surface px-2.5 py-1 text-right text-sm text-on-surface focus:border-primary focus:outline-none"
              />
            </div>
          </div>

          {mode === "what_if" && (
            <div className="grid grid-cols-2 gap-3 pt-1">
              <Stepper
                label="Attend next"
                value={futureAttend}
                onChange={setFutureAttend}
              />
              <Stepper
                label="Miss next"
                value={futureMiss}
                onChange={setFutureMiss}
              />
            </div>
          )}
        </section>

        {dashboardError && (
          <div className="rounded-[8px] border border-error/30 bg-error-container p-4 text-sm text-on-error-container">
            {dashboardError}
          </div>
        )}

        {!dashboardError && dashboard && !dashboard.available && (
          <div className="rounded-[8px] border border-outline-variant bg-surface-container-low p-4 text-sm text-on-surface-variant">
            Sync your attendance from Settings first to calculate against your real classes.
          </div>
        )}

        {error && (
          <div className="rounded-[8px] border border-error/30 bg-error-container p-4 text-sm text-on-error-container">
            {error}
          </div>
        )}

        {loading && !result && (
          <div className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4 text-xs text-on-surface-variant">
            Calculating...
          </div>
        )}

        {/* Deterministic Result Card */}
        {result && (
          <section className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-on-surface-variant">
                  {result.label}
                </p>
                <p className="tabular-nums-mono mt-0.5 text-xs text-on-surface-variant">
                  Current: {result.attended}/{result.conducted} ({formatPct(result.current_percentage)})
                </p>
              </div>
              {result.status && <StatusBadge status={result.status} />}
            </div>

            <div className="mt-4">
              {result.mode === "bunk" && (
                <>
                  <p className="font-display text-[32px] leading-9 text-on-surface">
                    {result.safe_bunks ?? 0}{" "}
                    <span className="text-xl text-on-surface-variant">
                      safe {(result.safe_bunks ?? 0) === 1 ? "bunk" : "bunks"}
                    </span>
                  </p>
                  <p className="mt-1 text-xs text-on-surface-variant">
                    {result.status === "below"
                      ? `Already below ${result.target_percentage}%. No absence is a safe bunk.`
                      : `Projected after missing ${result.safe_bunks ?? 0}: ${formatPct(result.projected_percentage ?? result.current_percentage)}`}
                  </p>
                </>
              )}

              {result.mode === "recovery" && (
                <>
                  {result.achievable ? (
                    <p className="font-display text-[32px] leading-9 text-on-surface">
                      {result.classes_needed ?? 0}{" "}
                      <span className="text-xl text-on-surface-variant">
                        consecutive {(result.classes_needed ?? 0) === 1 ? "class" : "classes"}
                      </span>
                    </p>
                  ) : (
                    <p className="font-display text-xl text-error">
                      Target not achievable
                    </p>
                  )}
                  <p className="mt-1 text-xs text-on-surface-variant">
                    {result.achievable
                      ? `Projected after attending: ${formatPct(result.projected_percentage ?? result.current_percentage)}`
                      : `Cannot reach ${result.target_percentage}% after missed classes.`}
                  </p>
                </>
              )}

              {result.mode === "what_if" && (
                <>
                  <div className="flex items-baseline gap-2.5">
                    <span className="font-display text-[32px] leading-9 text-on-surface">
                      {formatPct(result.projected_percentage ?? result.current_percentage)}
                    </span>
                    <span className="tabular-nums-mono text-sm text-on-surface-variant">
                      {result.projected_attended}/{result.projected_conducted}
                    </span>
                    {typeof result.delta === "number" && (
                      <span
                        className={`tabular-nums-mono text-xs font-semibold ${
                          result.delta >= 0 ? "text-success" : "text-error"
                        }`}
                      >
                        {result.delta >= 0 ? "+" : ""}
                        {result.delta.toFixed(2)}%
                      </span>
                    )}
                  </div>
                  <div className="mt-3">
                    <ProgressBar
                      percentage={result.projected_percentage ?? result.current_percentage}
                      target={result.target_percentage}
                      status={result.status ?? "unavailable"}
                      heightClass="h-2.5"
                    />
                  </div>
                </>
              )}
            </div>

            {loading && (
              <p className="mt-2 text-xs text-on-surface-variant">Updating...</p>
            )}
          </section>
        )}
      </div>
    </AppShell>
  );
}

function Stepper({
  label,
  value,
  onChange,
}: {
  label: string;
  value: number;
  onChange: (next: number) => void;
}) {
  return (
    <div className="rounded-[8px] border border-outline-variant bg-surface p-2.5">
      <p className="text-xs font-medium text-on-surface-variant">{label}</p>
      <div className="mt-2 flex items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => onChange(Math.max(0, value - 1))}
          aria-label={`Decrease ${label}`}
          className="flex h-8 w-8 items-center justify-center rounded-full border border-outline-variant bg-surface-container-lowest text-on-surface hover:bg-surface-container"
        >
          <Minus className="h-3.5 w-3.5" />
        </button>
        <span className="tabular-nums-mono text-lg font-semibold text-on-surface">
          {value}
        </span>
        <button
          type="button"
          onClick={() => onChange(Math.min(100, value + 1))}
          aria-label={`Increase ${label}`}
          className="flex h-8 w-8 items-center justify-center rounded-full border border-outline-variant bg-surface-container-lowest text-on-surface hover:bg-surface-container"
        >
          <Plus className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  );
}
