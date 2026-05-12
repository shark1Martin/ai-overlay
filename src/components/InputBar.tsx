import { useState, useRef, useEffect } from "react";

interface Props {
  onSend: (text: string) => void;
  isStreaming: boolean;
  hasApiKey: boolean;
  onOpenSettings: () => void;
}

export function InputBar({ onSend, isStreaming, hasApiKey, onOpenSettings }: Props) {
  const [text, setText] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  const handleSubmit = () => {
    const trimmed = text.trim();
    if (!trimmed || isStreaming) return;

    if (!hasApiKey) {
      onOpenSettings();
      return;
    }

    onSend(trimmed);
    setText("");
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  return (
    <div
      className="px-3 py-2.5 shrink-0"
      style={{ borderTop: "1px solid var(--overlay-border)" }}
    >
      <div
        className="flex items-end gap-2 rounded-lg px-3 py-2"
        style={{
          background: "var(--input-bg)",
          border: "1px solid var(--overlay-border)",
        }}
      >
        <textarea
          ref={inputRef}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={hasApiKey ? "Ask anything..." : "Set API key in settings first..."}
          rows={1}
          className="flex-1 bg-transparent outline-none resize-none text-sm leading-relaxed"
          style={{
            color: "var(--text-primary)",
            maxHeight: "80px",
          }}
        />
        <button
          onClick={handleSubmit}
          disabled={isStreaming || !text.trim()}
          className="p-1.5 rounded-md transition-all shrink-0 disabled:opacity-30"
          style={{
            background: text.trim() ? "var(--accent)" : "transparent",
            color: text.trim() ? "#fff" : "var(--text-secondary)",
          }}
        >
          {isStreaming ? (
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="currentColor"
              className="animate-spin"
            >
              <circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" strokeWidth="2" opacity="0.3" />
              <path d="M12 2a10 10 0 019.95 9" fill="none" stroke="currentColor" strokeWidth="2" />
            </svg>
          ) : (
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M22 2L11 13M22 2l-7 20-4-9-9-4 20-7z" />
            </svg>
          )}
        </button>
      </div>
    </div>
  );
}
