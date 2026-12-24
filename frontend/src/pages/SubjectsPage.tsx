import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { AppShell } from "../components/AppShell";
import { ProgressBar } from "../components/ProgressBar";
import { StatusBadge } from "../components/StatusBadge";
import { SubjectNamingBanner } from "../components/SubjectNamingBanner";
import { api, ApiError } from "../lib/api";
import { formatPct } from "../lib/format";
import type { DashboardResponse } from "../lib/types";

export function SubjectsPage() {
  const [data, setData] = useState<DashboardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const loadSeq = useRef(0);

  const loadSubjects = useCallback(async () => {
    const seq = ++loadSeq.current;
    try {
      const res = await api.getDashboard();
      if (seq !== loadSeq.current) return;
      setData(res);
      setError(null);
    } catch (err) {
      if (seq !== loadSeq.current) return;
      setError(err instanceof ApiError ? err.message : "Could not load subjects.");
    } finally {
      if (seq === loadSeq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSubjects();
  }, [loadSubjects]);

  return (
    <AppShell title="Subjects">
      {loading && (
        <div className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-6 text-sm text-on-surface-variant">
          Loading subjects...
        </div>
      )}
      {error && (
        <div className="rounded-[8px] border border-error/30 bg-error-container p-4 text-sm text-on-error-container">
          {error}
        </div>
      )}
      {!loading && !error && data && data.subjects.length === 0 && (
        <div className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-6 text-sm text-on-surface-variant">
          No subjects synced yet. Connect your portal in Settings to pull attendance records.
        </div>
      )}
      {!loading && !error && data && data.subjects.length > 0 && (
        <>
          <SubjectNamingBanner
            subjects={data.subjects}
            onSaved={() => void loadSubjects()}
          />
          <div className="space-y-2.5">
          {data.subjects.map((subj) => (
            <Link
              key={subj.subject_code}
              to={`/subjects/${encodeURIComponent(subj.subject_code)}`}
              className="block rounded-[8px] border border-outline-variant bg-surface-container-lowest p-3.5 transition-colors duration-100 hover:border-primary/40 hover:bg-surface-container-low"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-[15px] font-semibold text-on-surface">
                    {subj.subject_name}
                  </p>
                  <p className="tabular-nums-mono mt-0.5 text-xs text-on-surface-variant">
                    {subj.subject_code} · {subj.attended}/{subj.conducted}
                  </p>
                </div>
                <div className="shrink-0 text-right">
                  <p className="font-display text-xl text-on-surface">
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
                />
                <p className="mt-1.5 text-xs text-on-surface-variant">
                  {subj.status === "below"
                    ? subj.achievable && subj.classes_needed !== null
                      ? `Attend ${subj.classes_needed} consecutive classes to reach ${subj.target_percentage}%`
                      : `Target ${subj.target_percentage}% not achievable`
                    : subj.status === "unavailable"
                      ? "No classes conducted yet"
                      : `${subj.safe_bunks} safe ${subj.safe_bunks === 1 ? "bunk" : "bunks"}`}
                </p>
              </div>
            </Link>
          ))}
          </div>
        </>
      )}
    </AppShell>
  );
}
