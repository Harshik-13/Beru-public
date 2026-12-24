import { useEffect, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Calculator, Check, Pencil, X } from "lucide-react";
import { AppShell } from "../components/AppShell";
import { ProgressBar } from "../components/ProgressBar";
import { StatusBadge } from "../components/StatusBadge";
import { api, ApiError } from "../lib/api";
import { formatPct } from "../lib/format";
import type { SubjectAttendance } from "../lib/types";

export function SubjectDetailPage() {
  const { subjectCode = "" } = useParams();
  const [subject, setSubject] = useState<SubjectAttendance | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [editingName, setEditingName] = useState(false);
  const [nameDraft, setNameDraft] = useState("");
  const [savingName, setSavingName] = useState(false);
  const [nameError, setNameError] = useState<string | null>(null);

  const handleSaveName = async (e: FormEvent) => {
    e.preventDefault();
    if (!subject) return;
    const trimmed = nameDraft.trim();
    if (trimmed.length < 2) {
      setNameError("Enter at least 2 characters.");
      return;
    }
    setSavingName(true);
    setNameError(null);
    try {
      const saved = await api.saveSubjectAlias(subject.subject_code, trimmed);
      setSubject((prev) =>
        prev
          ? { ...prev, subject_name: saved.subject_name, name_source: saved.name_source }
          : prev,
      );
      setEditingName(false);
    } catch (err) {
      setNameError(err instanceof ApiError ? err.message : "Could not save name.");
    } finally {
      setSavingName(false);
    }
  };

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    setSubject(null);
    void (async () => {
      try {
        const res = await api.getSubject(subjectCode);
        if (active) setSubject(res);
      } catch (err) {
        if (active) {
          setError(err instanceof ApiError ? err.message : "Could not load subject.");
        }
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [subjectCode]);

  return (
    <AppShell title={subject ? subject.subject_name : "Subject detail"}>
      <div className="space-y-4">
        <Link
          to="/dashboard"
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-on-surface-variant hover:text-primary"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Back to dashboard</span>
        </Link>

        {loading && (
          <div className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-6 text-sm text-on-surface-variant">
            Loading subject...
          </div>
        )}

        {error && (
          <div className="rounded-[8px] border border-error/30 bg-error-container p-4 text-sm text-on-error-container">
            {error}
          </div>
        )}

        {!loading && !error && subject && (
          <>
            <section className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <p className="tabular-nums-mono text-xs font-medium text-on-surface-variant">
                    {subject.subject_code}
                  </p>
                  {editingName ? (
                    <form onSubmit={(e) => void handleSaveName(e)} className="mt-1 space-y-1.5">
                      <div className="flex items-center gap-1.5">
                        <input
                          type="text"
                          value={nameDraft}
                          onChange={(e) => setNameDraft(e.target.value)}
                          maxLength={100}
                          autoFocus
                          placeholder="e.g. Operating Systems"
                          className="min-w-0 flex-1 rounded-[6px] border border-outline-variant bg-surface px-2.5 py-1 text-sm text-on-surface focus:border-primary focus:outline-none"
                        />
                        <button
                          type="submit"
                          disabled={savingName}
                          aria-label="Save subject name"
                          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[6px] bg-primary text-on-primary disabled:opacity-50"
                        >
                          <Check className="h-4 w-4" />
                        </button>
                        <button
                          type="button"
                          disabled={savingName}
                          onClick={() => {
                            setEditingName(false);
                            setNameError(null);
                          }}
                          aria-label="Cancel rename"
                          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[6px] border border-outline-variant text-on-surface-variant disabled:opacity-50"
                        >
                          <X className="h-4 w-4" />
                        </button>
                      </div>
                      {nameError && <p className="text-xs text-error">{nameError}</p>}
                    </form>
                  ) : (
                    <div className="mt-0.5 flex items-center gap-2">
                      <h2 className="truncate text-lg font-semibold text-on-surface">
                        {subject.subject_name}
                      </h2>
                      <button
                        type="button"
                        onClick={() => {
                          setNameDraft(
                            subject.name_source === "code" ? "" : subject.subject_name,
                          );
                          setNameError(null);
                          setEditingName(true);
                        }}
                        aria-label="Edit subject name"
                        className="inline-flex shrink-0 items-center gap-1 rounded-[6px] border border-outline-variant px-1.5 py-0.5 text-[11px] font-medium text-on-surface-variant hover:border-primary/40 hover:text-primary"
                      >
                        <Pencil className="h-3 w-3" />
                        <span>{subject.name_source === "code" ? "Add name" : "Edit"}</span>
                      </button>
                    </div>
                  )}
                </div>
                <StatusBadge status={subject.status} />
              </div>

              <div className="mt-4 flex items-baseline gap-3">
                <span className="font-display text-[36px] leading-10 text-on-surface">
                  {formatPct(subject.percentage)}
                </span>
                <span className="tabular-nums-mono text-sm text-on-surface-variant">
                  {subject.attended}/{subject.conducted} classes
                </span>
              </div>

              <div className="mt-3">
                <ProgressBar
                  percentage={subject.percentage}
                  target={subject.target_percentage}
                  status={subject.status}
                  heightClass="h-2.5"
                />
                <p className="mt-2 text-xs text-on-surface-variant">
                  Target threshold:{" "}
                  <strong className="tabular-nums-mono text-on-surface">
                    {subject.target_percentage}%
                  </strong>
                </p>
              </div>
            </section>

            {/* Actionable insight banner */}
            <section
              className={`rounded-[8px] border p-4 text-sm ${
                subject.status === "below"
                  ? "border-error/30 bg-error-container text-on-error-container"
                  : subject.status === "at_target"
                    ? "border-warning/30 bg-warning-container text-on-warning-container"
                    : "border-success/30 bg-success-container text-on-success-container"
              }`}
            >
              {subject.status === "below" ? (
                subject.achievable && subject.classes_needed !== null ? (
                  <p>
                    Attend{" "}
                    <strong>
                      {subject.classes_needed} consecutive{" "}
                      {subject.classes_needed === 1 ? "class" : "classes"}
                    </strong>{" "}
                    to reach {subject.target_percentage}%.
                  </p>
                ) : (
                  <p>
                    Target {subject.target_percentage}% is not achievable because classes were previously missed.
                  </p>
                )
              ) : subject.status === "unavailable" ? (
                <p>No classes have been conducted in this subject yet.</p>
              ) : (
                <p>
                  You can miss{" "}
                  <strong>
                    {subject.safe_bunks} consecutive{" "}
                    {subject.safe_bunks === 1 ? "class" : "classes"}
                  </strong>{" "}
                  while staying at or above {subject.target_percentage}%.
                </p>
              )}
            </section>

            {/* Monthly breakdown when provided by Doctus */}
            {subject.monthly_conducted !== null && subject.monthly_attended !== null && (
              <section className="rounded-[8px] border border-outline-variant bg-surface-container-lowest p-4">
                <h3 className="text-sm font-semibold text-on-surface">
                  Monthly breakdown{subject.monthly_period ? ` (${subject.monthly_period})` : ""}
                </h3>
                <div className="mt-2 flex items-baseline justify-between">
                  <span className="tabular-nums-mono text-sm text-on-surface-variant">
                    {subject.monthly_attended}/{subject.monthly_conducted} classes
                  </span>
                  <span className="font-display text-xl text-on-surface">
                    {subject.monthly_percentage !== null
                      ? formatPct(subject.monthly_percentage)
                      : "—"}
                  </span>
                </div>
              </section>
            )}

            <Link
              to={`/calculator?subject=${encodeURIComponent(subject.subject_code)}`}
              className="flex w-full items-center justify-center gap-2 rounded-[8px] bg-primary px-4 py-3 text-sm font-semibold text-on-primary transition-colors duration-100 hover:bg-primary-container"
            >
              <Calculator className="h-4 w-4" />
              <span>Open in Calculator</span>
            </Link>
          </>
        )}
      </div>
    </AppShell>
  );
}
