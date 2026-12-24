import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { Send, ShieldCheck, Sparkles } from "lucide-react";
import { AppShell } from "../components/AppShell";
import { RichText } from "../components/RichText";
import { api, ApiError } from "../lib/api";
import type { AssistantToolResult, DialogueState } from "../lib/types";

interface ChatTurn {
  id: number;
  role: "user" | "assistant" | "error";
  text: string;
  results?: AssistantToolResult[];
}

const PROMPT_CHIPS = [
  "What is my overall attendance?",
  "Which subjects are below 75%?",
  "How many classes can I bunk in OS?",
  "What if I miss the next 3 classes?",
];

export function AssistantPage() {
  const [params, setParams] = useSearchParams();
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const nextId = useRef(1);
  const firedInitial = useRef(false);
  const dialogueStateRef = useRef<DialogueState | null>(null);

  const sendQuestion = useCallback(async (q: string) => {
    const trimmed = q.trim();
    if (!trimmed) return;
    setTurns((prev) => [...prev, { id: nextId.current++, role: "user", text: trimmed }]);
    setInput("");
    setBusy(true);

    try {
      const res = await api.askAssistant(trimmed, dialogueStateRef.current);
      if (res.state) dialogueStateRef.current = res.state;
      setTurns((prev) => [
        ...prev,
        {
          id: nextId.current++,
          role: "assistant",
          text: res.answer,
          results: res.results,
        },
      ]);
    } catch (err) {
      const msg =
        err instanceof ApiError && err.status === 503
          ? "The AI assistant is temporarily unavailable. Your dashboard and calculator still work normally."
          : err instanceof ApiError
            ? err.message
            : "Could not reach the assistant right now.";
      setTurns((prev) => [...prev, { id: nextId.current++, role: "error", text: msg }]);
    } finally {
      setBusy(false);
    }
  }, []);

  // Auto-submit query forwarded from Dashboard Option B's Gemini composer bar
  useEffect(() => {
    const initialQ = params.get("q");
    if (initialQ && !firedInitial.current) {
      firedInitial.current = true;
      setParams({}, { replace: true });
      void sendQuestion(initialQ);
    }
  }, [params, setParams, sendQuestion]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!busy) void sendQuestion(input);
  };

  return (
    <AppShell title="Assistant">
      <div className="flex min-h-[calc(100vh-11rem)] flex-col gap-4">
        {/* Privacy note */}
        <div className="flex items-start gap-2 rounded-[8px] border border-outline-variant bg-surface-container-low px-3 py-2 text-xs text-on-surface-variant">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-secondary" />
          <span>
            Attendance-only assistant. Only non-identifying attendance counts are shared—never your password, cookies, or roll number.
          </span>
        </div>

        {/* Empty state + Quick prompts */}
        {turns.length === 0 && (
          <div className="space-y-4 py-4">
            <div className="flex items-center gap-2">
              <Sparkles className="h-5 w-5 text-primary" />
              <h2 className="font-display text-xl text-on-surface">
                Ask anything about your attendance
              </h2>
            </div>
            <div className="flex flex-wrap gap-2">
              {PROMPT_CHIPS.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  onClick={() => void sendQuestion(chip)}
                  className="rounded-full border border-outline-variant bg-surface-container-lowest px-3.5 py-2 text-xs font-medium text-on-surface transition-colors duration-100 hover:border-primary/40 hover:bg-surface-variant hover:text-primary"
                >
                  {chip}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Chat turns */}
        <div className="flex-1 space-y-3 pb-24 md:pb-6">
          {turns.map((turn) => (
            <div
              key={turn.id}
              className={`flex flex-col ${turn.role === "user" ? "items-end" : "items-start"}`}
            >
              <div
                className={`max-w-[90%] rounded-[12px] px-3.5 py-2.5 text-sm ${
                  turn.role === "user"
                    ? "bg-primary text-on-primary"
                    : turn.role === "error"
                      ? "border border-error/30 bg-error-container text-on-error-container"
                      : "border border-outline-variant bg-surface-container-lowest text-on-surface"
                }`}
              >
                {turn.role === "assistant" ? (
                  <RichText text={turn.text} />
                ) : (
                  <p className="whitespace-pre-wrap">{turn.text}</p>
                )}
              </div>
              {turn.results && turn.results.length > 0 && (
                <div className="mt-2 w-full max-w-[90%] space-y-2">
                  {turn.results.map((item, idx) => (
                    <ToolResultCard key={`${turn.id}-${idx}`} result={item} />
                  ))}
                </div>
              )}
            </div>
          ))}
          {busy && (
            <div className="inline-flex items-center gap-2 rounded-[12px] border border-outline-variant bg-surface-container-lowest px-3.5 py-2 text-xs text-on-surface-variant">
              <Sparkles className="h-3.5 w-3.5 text-primary" />
              <span>Checking your attendance...</span>
            </div>
          )}
        </div>

        {/* Composer */}
        <div className="sticky bottom-16 -mx-1 bg-surface pt-2 pb-1 md:bottom-2">
          <form
            onSubmit={handleSubmit}
            className="flex items-center gap-2 rounded-full border border-outline-variant bg-surface-container-lowest px-3.5 py-2 focus-within:border-primary"
          >
            <Sparkles className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask about attendance, bunks, or what-if..."
              maxLength={500}
              className="min-w-0 flex-1 bg-transparent text-sm text-on-surface placeholder:text-on-surface-variant focus:outline-none"
            />
            <button
              type="submit"
              disabled={busy || !input.trim()}
              aria-label="Send message"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary text-on-primary transition-colors duration-100 hover:bg-primary-container disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5" />
            </button>
          </form>
        </div>
      </div>
    </AppShell>
  );
}

function ToolResultCard({ result }: { result: AssistantToolResult }) {
  const out = result.output;
  if (out.error) {
    const errCode = String(out.error);
    if (errCode === "ambiguous_subject" && Array.isArray(out.matches)) {
      const matches = out.matches as Array<Record<string, unknown>>;
      return (
        <div className="rounded-[8px] border border-outline-variant bg-surface-container-low p-3 text-xs">
          <p className="font-semibold text-on-surface">Multiple matching subjects</p>
          <div className="mt-1.5 space-y-1">
            {matches.map((m, i) => (
              <div key={i} className="flex items-center justify-between gap-2">
                <span className="truncate text-on-surface">
                  {String(m.subject_name ?? m.scope ?? m.subject_code)}
                  {m.subject_code ? ` (${String(m.subject_code)})` : ""}
                </span>
                {typeof m.percentage === "number" && (
                  <span className="tabular-nums-mono shrink-0 text-on-surface-variant font-medium">
                    {m.percentage.toFixed(m.percentage % 1 === 0 ? 1 : 2)}%
                  </span>
                )}
              </div>
            ))}
          </div>
        </div>
      );
    }
    if (errCode === "subject_not_found" && Array.isArray(out.available_subjects)) {
      const avail = out.available_subjects as Array<Record<string, unknown>>;
      return (
        <div className="rounded-[8px] border border-outline-variant bg-surface-container-low p-3 text-xs text-on-surface-variant">
          <p className="font-semibold text-on-surface">Subject not found. Available subjects:</p>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {avail.map((s, i) => (
              <span
                key={i}
                className="rounded-full border border-outline-variant bg-surface-container-lowest px-2 py-0.5 text-[11px] text-on-surface"
              >
                {s.subject_name && s.subject_name !== s.subject_code
                  ? `${String(s.subject_name)} (${String(s.subject_code)})`
                  : String(s.subject_code)}
              </span>
            ))}
          </div>
        </div>
      );
    }
    const friendly =
      errCode === "subject_not_found"
        ? "Could not find a matching subject."
        : errCode === "ambiguous_subject"
          ? "More than one subject matched your query."
          : errCode === "subject_required"
            ? "Please specify a subject code or name."
            : "Could not complete that lookup.";
    return (
      <div className="rounded-[8px] border border-outline-variant bg-surface-container-low px-3 py-2 text-xs text-on-surface-variant">
        {friendly}
      </div>
    );
  }
  if (result.tool === "list_subjects" && Array.isArray(out.subjects)) {
    const items = out.subjects as Array<Record<string, unknown>>;
    return (
      <div className="rounded-[8px] border border-outline-variant bg-surface-container-low p-3 text-xs">
        <p className="font-semibold text-on-surface">Subjects ({items.length})</p>
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {items.map((s, i) => (
            <span
              key={i}
              className="rounded-full border border-outline-variant bg-surface-container-lowest px-2 py-0.5 text-[11px] text-on-surface"
            >
              {s.subject_name && s.subject_name !== s.subject_code
                ? `${String(s.subject_name)} (${String(s.subject_code)})`
                : String(s.subject_code)}
            </span>
          ))}
        </div>
      </div>
    );
  }
  const scope = typeof out.scope === "string" ? out.scope : null;
  const pct =
    typeof out.projected_percentage === "number"
      ? out.projected_percentage
      : typeof out.percentage === "number"
        ? out.percentage
        : null;
  const att =
    typeof out.projected_attended === "number"
      ? out.projected_attended
      : typeof out.attended === "number"
        ? out.attended
        : null;
  const cond =
    typeof out.projected_conducted === "number"
      ? out.projected_conducted
      : typeof out.conducted === "number"
        ? out.conducted
        : null;

  if (result.tool === "list_subjects_below_target" && Array.isArray(out.subjects)) {
    const items = out.subjects as Array<Record<string, unknown>>;
    return (
      <div className="rounded-[8px] border border-outline-variant bg-surface-container-low p-3 text-xs">
        <p className="font-semibold text-on-surface">
          Below {String(out.threshold_percentage ?? 75)}% ({items.length})
        </p>
        <div className="mt-1.5 space-y-1">
          {items.map((s, i) => (
            <div key={i} className="flex items-center justify-between gap-2">
              <span className="truncate text-on-surface">{String(s.scope ?? s.subject_code)}</span>
              <span className="tabular-nums-mono shrink-0 text-error font-semibold">
                {String(s.percentage)}% ({String(s.attended)}/{String(s.conducted)})
              </span>
            </div>
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-3 rounded-[8px] border border-outline-variant bg-surface-container-low px-3 py-2 text-xs">
      <div className="min-w-0">
        <p className="truncate font-semibold text-on-surface">{scope ?? result.tool}</p>
        {typeof out.safe_bunks === "number" && (
          <p className="text-on-surface-variant">Safe bunks: {out.safe_bunks}</p>
        )}
        {typeof out.classes_needed === "number" && out.classes_needed > 0 && (
          <p className="text-on-surface-variant">Classes needed: {out.classes_needed}</p>
        )}
      </div>
      {pct !== null && (
        <div className="shrink-0 text-right">
          <p className="font-display text-lg text-on-surface">{pct.toFixed(pct % 1 === 0 ? 1 : 2)}%</p>
          {att !== null && cond !== null && (
            <p className="tabular-nums-mono text-on-surface-variant">
              {att}/{cond}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
