import { useState } from "react";
import type { ScreenContext } from "../App";

interface Props {
  context: ScreenContext;
}

export function ContextPreview({ context }: Props) {
  const [expanded, setExpanded] = useState(false);

  const preview =
    context.visible_text.length > 120
      ? context.visible_text.slice(0, 120) + "..."
      : context.visible_text;

  return (
    <div
      className="px-3 py-2 shrink-0 cursor-pointer select-none"
      style={{ borderBottom: "1px solid var(--overlay-border)" }}
      onClick={() => setExpanded((v) => !v)}
    >
      <div className="flex items-center gap-1.5">
        <svg
          width="12"
          height="12"
          viewBox="0 0 24 24"
          fill="none"
          stroke="var(--accent)"
          strokeWidth="2"
        >
          <rect x="2" y="3" width="20" height="14" rx="2" ry="2" />
          <path d="M8 21h8M12 17v4" />
        </svg>
        <span className="text-xs font-medium" style={{ color: "var(--accent)" }}>
          {context.process_name || "Unknown"}
        </span>
        <span
          className="text-xs truncate"
          style={{ color: "var(--text-secondary)" }}
        >
          — {context.window_title || "No title"}
        </span>
        <svg
          width="10"
          height="10"
          viewBox="0 0 24 24"
          fill="none"
          stroke="var(--text-secondary)"
          strokeWidth="2"
          className={`ml-auto transition-transform ${expanded ? "rotate-180" : ""}`}
        >
          <path d="M6 9l6 6 6-6" />
        </svg>
      </div>
      {expanded && context.visible_text && (
        <pre
          className="text-xs mt-1.5 whitespace-pre-wrap font-mono leading-relaxed max-h-32 overflow-y-auto"
          style={{ color: "var(--text-secondary)" }}
        >
          {context.visible_text}
        </pre>
      )}
      {!expanded && context.visible_text && (
        <p className="text-xs mt-1 truncate" style={{ color: "var(--text-secondary)", opacity: 0.7 }}>
          {preview}
        </p>
      )}
    </div>
  );
}
