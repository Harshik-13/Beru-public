import { useState } from "react";
import { Check, Sparkles } from "lucide-react";
import { api, ApiError } from "../lib/api";
import type { SubjectAttendance, SubjectNameSuggestion } from "../lib/types";

interface SubjectNamingBannerProps {
  subjects: SubjectAttendance[];
  onSaved: () => void;
}

export function SubjectNamingBanner({
  subjects,
  onSaved,
}: SubjectNamingBannerProps) {
  const unresolved = subjects.filter((s) => s.name_source === "code");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [sources, setSources] = useState<Record<string, SubjectNameSuggestion["source"]>>({});
  const [suggesting, setSuggesting] = useState(false);
  const [savingCodes, setSavingCodes] = useState<Record<string, boolean>>({});
  const [notice, setNotice] = useState<string | null>(null);

  if (unresolved.length === 0) return null;

  const handleSuggest = async () => {
    setSuggesting(true);
    setNotice(null);
    try {
      const res = await api.suggestSubjectNames();
      if (res.suggestions.length > 0) {
        const filledCodes: string[] = [];
        setDrafts((prev) => {
          const next = { ...prev };
          for (const item of res.suggestions) {
            if (!(prev[item.subject_code] ?? "").trim()) {
              next[item.subject_code] = item.suggested_name;
              filledCodes.push(item.subject_code);
            }
          }
          return next;
        });
        setSources((prev) => {
          const next = { ...prev };
          for (const item of res.suggestions) {
            if (filledCodes.includes(item.subject_code)) {
              next[item.subject_code] = item.source;
            }
          }
          return next;
        });
      }
      if (!res.llm_available) {
        setNotice("Auto-suggestions are unavailable right now. You can type names manually below.");
      } else if (res.suggestions.length === 0) {
        setNotice("No confident matches found. Type your subject names below and confirm.");
      } else {
        setNotice("Suggestions are unverified guesses — please confirm or edit each name.");
      }
    } catch (err) {
      setNotice(
        err instanceof ApiError
          ? err.message
          : "Could not fetch suggestions right now. You can enter names manually.",
      );
    } finally {
      setSuggesting(false);
    }
  };

  const handleConfirm = async (code: string) => {
    const name = (drafts[code] ?? "").trim();
    if (name.length < 2) {
      setNotice("Enter at least 2 characters before confirming.");
      return;
    }
    setSavingCodes((prev) => ({ ...prev, [code]: true }));
    setNotice(null);
    try {
      await api.saveSubjectAlias(code, name);
      onSaved();
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : "Could not save subject name.");
    } finally {
      setSavingCodes((prev) => {
        const next = { ...prev };
        delete next[code];
        return next;
      });
    }
  };

  return (
    <section
      aria-label="Confirm subject names"
      className="mb-4 rounded-[8px] border border-outline-variant bg-surface-container-low p-3.5"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-on-surface">
            Confirm subject names ({unresolved.length})
          </h2>
          <p className="mt-0.5 text-xs text-on-surface-variant">
            Doctus provides codes only. Save names once so Beru understands queries like DBMS or OS.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void handleSuggest()}
          disabled={suggesting}
          className="inline-flex items-center gap-1.5 rounded-[8px] border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 text-xs font-semibold text-primary transition-colors duration-100 hover:bg-surface-variant disabled:opacity-60"
        >
          <Sparkles className="h-3.5 w-3.5" />
          <span>{suggesting ? "Suggesting..." : "Suggest names"}</span>
        </button>
      </div>

      {notice && (
        <p className="mt-2 text-xs text-on-surface-variant">{notice}</p>
      )}

      <div className="mt-3 space-y-2">
        {unresolved.map((subj) => {
          const code = subj.subject_code.toUpperCase();
          const draft = drafts[code] ?? "";
          const src = sources[code];
          const isSaving = Boolean(savingCodes[code]);
          return (
            <div
              key={subj.subject_code}
              className="flex flex-col gap-1.5 rounded-[8px] border border-outline-variant bg-surface-container-lowest p-2.5 sm:flex-row sm:items-center"
            >
              <div className="min-w-0 sm:w-32 sm:shrink-0">
                <p className="tabular-nums-mono truncate text-xs font-semibold text-on-surface">
                  {subj.subject_code}
                </p>
                {src && (
                  <p className="text-[11px] text-warning font-medium">
                    {src === "catalog" ? "Catalog match" : "Suggested — confirm"}
                  </p>
                )}
              </div>
              <input
                type="text"
                value={draft}
                maxLength={100}
                onChange={(e) =>
                  setDrafts((prev) => ({ ...prev, [code]: e.target.value }))
                }
                placeholder="e.g. Database Management Systems"
                aria-label={`Subject name for ${subj.subject_code}`}
                className="min-w-0 flex-1 rounded-[6px] border border-outline-variant bg-surface px-2.5 py-1.5 text-xs text-on-surface placeholder:text-on-surface-variant focus:border-primary focus:outline-none"
              />
              <button
                type="button"
                disabled={isSaving || draft.trim().length < 2}
                onClick={() => void handleConfirm(code)}
                className="inline-flex shrink-0 items-center justify-center gap-1 rounded-[6px] bg-primary px-3 py-1.5 text-xs font-semibold text-on-primary transition-colors duration-100 hover:bg-primary-container disabled:opacity-50"
              >
                <Check className="h-3.5 w-3.5" />
                <span>{isSaving ? "Saving..." : "Confirm"}</span>
              </button>
            </div>
          );
        })}
      </div>
    </section>
  );
}
