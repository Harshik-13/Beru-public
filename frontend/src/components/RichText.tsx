import { Fragment, type ReactNode } from "react";

const INLINE_TOKEN_RE = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*)/g;

function renderInline(line: string, keyPrefix: string): ReactNode[] {
  const parts = line.split(INLINE_TOKEN_RE);
  return parts.map((part, idx) => {
    const key = `${keyPrefix}-${idx}`;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={key} className="font-semibold text-on-surface">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={key}
          className="rounded bg-surface-container px-1 py-0.5 font-mono text-[0.85em]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
      return (
        <em key={key} className="italic">
          {part.slice(1, -1)}
        </em>
      );
    }
    return <Fragment key={key}>{part}</Fragment>;
  });
}

/**
 * Zero-dependency, XSS-safe inline text renderer for assistant replies.
 * Uses pure React JSX (never dangerouslySetInnerHTML).
 */
export function RichText({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let bulletItems: ReactNode[] = [];

  const flushBullets = (endIdx: number) => {
    if (bulletItems.length > 0) {
      blocks.push(
        <ul key={`ul-${endIdx}`} className="ml-4 list-disc space-y-1">
          {bulletItems}
        </ul>,
      );
      bulletItems = [];
    }
  };

  lines.forEach((rawLine, idx) => {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      flushBullets(idx);
      return;
    }

    const bulletMatch = /^[-*•]\s+(.+)$/.exec(trimmed);
    if (bulletMatch) {
      bulletItems.push(
        <li key={`li-${idx}`}>{renderInline(bulletMatch[1], `li-${idx}`)}</li>,
      );
      return;
    }

    flushBullets(idx);
    const cleanedHeading = trimmed.replace(/^#{1,6}\s+/, "");
    blocks.push(
      <p key={`p-${idx}`} className="leading-relaxed">
        {renderInline(cleanedHeading, `p-${idx}`)}
      </p>,
    );
  });

  flushBullets(lines.length);

  return <div className="space-y-1.5">{blocks}</div>;
}
