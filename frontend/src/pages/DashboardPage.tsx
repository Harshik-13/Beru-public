import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ArrowRight,
  ChevronRight,
  RefreshCw,
  Send,
  Sparkles,
} from "lucide-react";
import { AppShell } from "../components/AppShell";
import { ProgressBar } from "../components/ProgressBar";
import { StatusBadge } from "../components/StatusBadge";
import { api, ApiError } from "../lib/api";
import { formatPct, formatRelativeTime } from "../lib/format";
import type { DashboardResponse } from "../lib/types";

const QUICK_PROMPTS = [
  "Subjects below 75%?",
  "Safe bunks in OS?",
  "If I miss 3 classes?",
];

export function DashboardPage() {
  const navigate = useNavigate();
  const [data, setData] = useState<DashboardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [question, setQuestion] = useState("");
  const loadSeq = useRef(0);

  const loadDashboard = useCallback(async () => {
    const seq = ++loadSeq.current;
    try {
      setError(null);
      const res = await api.getDashboard();
      if (seq !== loadSeq.current) return;
      setData(res);
    } catch (err) {
      if (seq !== loadSeq.current) return;
      setError(err instanceof ApiError ? err.message : "Could not load attendance.");
    } finally {
      if (seq === loadSeq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  const handleSync = async () => {
    setSyncing(true);
    setSyncNotice(null);
    try {
      await api.syncPortal();
      setSyncNotice("Attendance synced from Doctus.");
      await loadDashboard();
    } catch (err) {
      if (err instanceof ApiError) {
        setSyncNotice(
          err.errorCode === "SYNC_IN_PROGRESS"
            ? "A sync is already running."
            : err.errorCode === "PORTAL_NOT_CONNECTED"
              ? "Connect your college portal in Settings first."
              : "Sync unavailable. Showing last saved snapshot.",
        );
      } else {
        setSyncNotice("Sync unavailable. Showing last saved snapshot.");
      }
    } finally {
      setSyncing(false);
    }
  };

  const askNow = (promptText: string) => {
    const trimmed = promptText.trim();
    if (!trimmed) return;
    navigate(`/assistant?q=${encodeURIComponent(trimmed)}`);
  };

  const handleAskSubmit = (e: FormEvent) => {
    e.preventDefault();
    askNow(question);
  };

  const headerRight = (
    <button
      type="button"
      onClick={handleSync}
      disabled={syncing}
      className="inline-flex items-center gap-1.5 rounded-[8px] border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs font-semibold text-on-surface transition-colors duration-100 hover:bg-surface-container disabled:opacity-60"
    >
      <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
      <span>{syncing ? "Syncing..." : "Sync now"}</span>
    </button>
  );

  return (
    <AppShell title="Dashboard" headerRight={headerRight}>
      <div className="space-y-4">
        {/* Gemini-inspired inline prompt bar (Dashboard Option B) */}
        <section className="space-y-2.5" aria-label="Ask attendance assistant">
          <form
            onSubmit={handleAskSubmit}
            className="flex items-center gap-2 rounded-full border border-outline-variant bg-surface-container-lowest px-3.5 py-2 focus-within:border-primary"
          >
            <Sparkles className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
            <input
              type="text"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Ask anything about your attendance..."
              maxLength={500}
              className="min-w-0 flex-1 bg-transparent text-sm text-on-surface placeholder:text-on-surface-variant focus:outline-none"
            />
            <button
              type="submit"
              aria-label="Ask assistant"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary text-on-primary transition-colors duration-100 hover:bg-primary-container disabled:opacity-50"
              disabled={!question.trim()}
            >
              <Send className="h-3.5 w-3.5" />
            </button>
          </form>
          <div className="no-scrollbar flex gap-2 overflow-x-auto pb-0.5">
            {QUICK_PROMPTS.map((chip) => (
              <button
                key={chip}
                type="button"
                onClick={() => askNow(chip)}
                className="shrink-0 rounded-full border border-outline-variant bg-surface-container-low px-3 py-1 text-xs font-medium text-on-surface-variant transition-colors duration-100 hover:border-primary/40 hover:bg-surface-variant hover:text-primary"
              >
                {chip}
              </button>
            ))}
          </div>
        </section>

        {syncNotice && (
          <div className="rounded-[8px] border border-outline-variant bg-surface-container-low px-3 py-2 text-xs text-on-surface-variant">
            {syncNotice}
          </div>
        )}

        {loading && (
          <div className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-6 text-sm text-on-surface-variant">
            Loading attendance...
          </div>
        )}

        {error && !loading && (
          <div className="rounded-[8px] border border-error/30 bg-error-container p-4 text-sm text-on-error-container">
            {error}
          </div>
        )}

        {!loading && !error && data && !data.available && (
          <div className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-6">
            <h2 className="font-display text-xl text-on-surface">
              No attendance synced yet
            </h2>
            <p className="mt-1.5 text-sm text-on-surface-variant">
              Connect your Doctus college portal account in Settings to pull your live attendance records.
            </p>
            <Link
              to="/settings"
              className="mt-4 inline-flex items-center gap-2 rounded-[8px] bg-primary px-4 py-2.5 text-sm font-semibold text-on-primary transition-colors duration-100 hover:bg-primary-container"
            >
              <span>Connect Portal</span>
              <ArrowRight className="h-4 w-4" />
            </Link>
          </div>
        )}

        {!loading && !error && data && data.available && data.overall && (
          <>
            {/* Overall Attendance Summary Card */}
            <section className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wide text-on-surface-variant">
                    Overall attendance
                  </p>
                  <div className="mt-1 flex items-baseline gap-2.5">
                    <span className="font-display text-[32px] leading-9 tracking-tight text-on-surface">
                      {formatPct(data.overall.percentage)}
                    </span>
                    <span className="tabular-nums-mono text-sm text-on-surface-variant">
                      {data.overall.attended}/{data.overall.conducted}
                    </span>
                  </div>
                </div>
                <StatusBadge status={data.overall.status} />
              </div>

              <div className="mt-3">
                <ProgressBar
                  percentage={data.overall.percentage}
                  target={data.target_percentage}
                  status={data.overall.status}
                  heightClass="h-2.5"
                  label="Overall attendance progress"
                />
                <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-on-surface-variant">
                  <span>
                    Target: <strong className="tabular-nums-mono text-on-surface">{data.target_percentage}%</strong>
                    {" · "}
                    {data.overall.status === "below"
                      ? data.overall.achievable && data.overall.classes_needed !== null
                        ? `Attend ${data.overall.classes_needed} classes to recover`
                        : "Target not achievable this term"
                      : `${data.overall.safe_bunks} safe ${data.overall.safe_bunks === 1 ? "bunk" : "bunks"}`}
                  </span>
                  <span className={data.sync.is_stale ? "text-warning font-medium" : ""}>
                    {formatRelativeTime(data.sync.last_successful_sync_at)}
                  </span>
                </div>
              </div>
            </section>

            {/* Vertically Scrollable Subject Cards (Option B edit) */}
            <section aria-label="Subjects">
              <div className="mb-2.5 flex items-center justify-between">
                <h2 className="text-sm font-semibold text-on-surface">
                  Subjects ({data.subjects.length})
                </h2>
                <Link
                  to="/subjects"
                  className="inline-flex items-center gap-0.5 text-xs font-semibold text-primary hover:underline"
                >
                  <span>View all</span>
                  <ChevronRight className="h-3.5 w-3.5" />
                </Link>
              </div>

              <div className="relative">
                <div className="max-h-[312px] space-y-2.5 overflow-y-auto pr-1 pb-6">
                  {data.subjects.map((subj) => (
                    <Link
                      key={subj.subject_code}
                      to={`/subjects/${encodeURIComponent(subj.subject_code)}`}
                      className="block rounded-[8px] border border-outline-variant bg-surface-container-lowest p-3.5 transition-colors duration-100 hover:border-primary/40 hover:bg-surface-container-low"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <p className="truncate text-[15px] font-semibold leading-5 text-on-surface">
                            {subj.subject_name}
                          </p>
                          <p className="tabular-nums-mono mt-0.5 text-xs text-on-surface-variant">
                            {subj.subject_code} · {subj.attended}/{subj.conducted}
                          </p>
                        </div>
                        <div className="shrink-0 text-right">
                          <p className="font-display text-xl leading-6 text-on-surface">
                            {formatPct(subj.percentage)}
                          </p>
                          <div className="mt-1">
                            <StatusBadge status={subj.status} />
                          </div>
                        </div>
                      </div>

                      <div className="mt-3">
                        <ProgressBar
                          percentage={subj.percentage}
                          target={subj.target_percentage}
                          status={subj.status}
                          label={`${subj.subject_name} attendance progress`}
                        />
                        <p className="mt-1.5 text-xs text-on-surface-variant">
                          {subj.status === "below"
                            ? subj.achievable && subj.classes_needed !== null
                              ? `Attend ${subj.classes_needed} consecutive ${subj.classes_needed === 1 ? "class" : "classes"} to reach ${subj.target_percentage}%`
                              : `Cannot reach ${subj.target_percentage}% after missed classes`
                            : subj.status === "unavailable"
                              ? "No classes conducted yet"
                              : `${subj.safe_bunks} safe ${subj.safe_bunks === 1 ? "bunk" : "bunks"} remaining`}
                        </p>
                      </div>
                    </Link>
                  ))}
                </div>
                {data.subjects.length > 2 && (
                  <div
                    className="pointer-events-none absolute right-0 bottom-0 left-0 h-8 bg-gradient-to-t from-surface to-transparent"
                    aria-hidden="true"
                  />
                )}
              </div>
            </section>
          </>
        )}
      </div>
    </AppShell>
  );
}
