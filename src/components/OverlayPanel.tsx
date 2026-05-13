import { useEffect, useRef, useState } from "react";
import {
  X,
  Settings as SettingsIcon,
  Trash2,
  ArrowUp,
  Loader2,
  ChevronDown,
  GripHorizontal,
  Sparkles,
} from "lucide-react";

export interface OverlayMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  timestamp: number;
}

export interface ScreenContext {
  window_title: string;
  process_name: string;
  visible_text: string;
  monitor_name: string;
  screenshot_mime: string;
  screenshot_base64: string;
}

export interface Props {
  messages: OverlayMessage[];
  screenContext: ScreenContext | null;
  apiKey: string;
  provider: "openai" | "gemini";
  showSettings: boolean;
  sendScreenImage: boolean;
  actOnPc: boolean;
  agentSteps: string[];
  onSendScreenImageChange: (value: boolean) => void;
  onActOnPcChange: (value: boolean) => void;
  onToggleSettings: () => void;
  onSaveApiKey: (key: string) => void;
  onChangeProvider: (provider: "openai" | "gemini") => void;
  onAddMessage: (msg: {
    id: string;
    role: "user";
    content: string;
    timestamp: number;
  }) => void;
  onUpdateLastAssistant: (content: string) => void;
  onSetScreenContext: (ctx: any) => void;
  onClear: () => void;
  onClose: () => void;
}

export function OverlayPanel(props: Props) {
  const {
    messages,
    screenContext,
    apiKey,
    provider,
    showSettings,
    sendScreenImage,
    actOnPc,
    agentSteps,
    onSendScreenImageChange,
    onActOnPcChange,
    onToggleSettings,
    onSaveApiKey,
    onChangeProvider,
    onAddMessage,
    onClear,
    onClose,
  } = props;

  const [input, setInput] = useState("");
  const [keyDraft, setKeyDraft] = useState(apiKey);
  const [launchAtStartup, setLaunchAtStartup] = useState(false);
  const [contextExpanded, setContextExpanded] = useState(false);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  const lastAssistant = messages[messages.length - 1];
  const streaming =
    lastAssistant?.role === "assistant" && lastAssistant.content === "";

  useEffect(() => {
    setKeyDraft(apiKey);
  }, [apiKey]);

  useEffect(() => {
    if (taRef.current) {
      taRef.current.style.height = "auto";
      const max = 24 * 3 + 16; // ~3 lines
      taRef.current.style.height =
        Math.min(taRef.current.scrollHeight, max) + "px";
    }
  }, [input]);

  useEffect(() => {
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages.length, lastAssistant?.content]);

  const send = () => {
    const text = input.trim();
    if (!text || streaming) return;
    onAddMessage({
      id: crypto.randomUUID(),
      role: "user",
      content: text,
      timestamp: Date.now(),
    });
    setInput("");
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const placeholder = provider === "openai" ? "sk-..." : "AIza...";

  return (
    <div
      className="flex h-full w-[420px] flex-col overflow-hidden rounded-2xl border border-white/15 text-zinc-100 shadow-[0_20px_60px_-15px_rgba(0,0,0,0.7)] backdrop-blur-3xl backdrop-saturate-150"
      style={{
        backgroundColor: "rgba(20,20,24,0.55)",
        backgroundImage:
          "linear-gradient(135deg, rgba(255,255,255,0.06) 0%, rgba(255,255,255,0.01) 50%, rgba(255,255,255,0.04) 100%)",
        fontFamily:
          "-apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', sans-serif",
      }}
    >
      {/* Header / drag area */}
      <div
        data-tauri-drag-region
        className="flex select-none items-center justify-between border-b border-white/5 px-3 py-2.5"
      >
        <div data-tauri-drag-region className="flex items-center gap-2">
          <div className="flex h-6 w-6 items-center justify-center rounded-md bg-gradient-to-br from-indigo-500 to-fuchsia-500">
            <Sparkles className="h-3.5 w-3.5 text-white" />
          </div>
          <span className="text-[13px] font-medium tracking-tight text-zinc-200">
            Assistant
          </span>
          <GripHorizontal className="h-3.5 w-3.5 text-zinc-600" />
        </div>
        <div className="flex items-center gap-0.5">
          <IconBtn onClick={onClear} title="Clear chat">
            <Trash2 className="h-3.5 w-3.5" />
          </IconBtn>
          <IconBtn
            onClick={onToggleSettings}
            title="Settings"
            active={showSettings}
          >
            <SettingsIcon className="h-3.5 w-3.5" />
          </IconBtn>
          <IconBtn onClick={onClose} title="Close">
            <X className="h-4 w-4" />
          </IconBtn>
        </div>
      </div>

      {/* Settings */}
      <div
        className={`grid overflow-hidden border-b border-white/5 bg-black/20 transition-[grid-template-rows] duration-300 ease-out ${
          showSettings ? "grid-rows-[1fr]" : "grid-rows-[0fr]"
        }`}
      >
        <div className="overflow-hidden">
          <div className="space-y-3 px-3 py-3">
            {/* Segmented */}
            <div className="flex rounded-lg bg-white/5 p-0.5">
              {(["openai", "gemini"] as const).map((p) => (
                <button
                  key={p}
                  onClick={() => onChangeProvider(p)}
                  className={`flex-1 rounded-md px-2 py-1.5 text-[12px] font-medium transition-all ${
                    provider === p
                      ? "bg-white/10 text-white shadow-sm"
                      : "text-zinc-400 hover:text-zinc-200"
                  }`}
                >
                  {p === "openai" ? "OpenAI" : "Gemini"}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-2">
              <input
                type="password"
                value={keyDraft}
                onChange={(e) => setKeyDraft(e.target.value)}
                placeholder={placeholder}
                className="flex-1 rounded-md border border-white/10 bg-black/30 px-2.5 py-1.5 text-[12px] text-zinc-100 placeholder:text-zinc-600 outline-none transition focus:border-indigo-400/60 focus:ring-2 focus:ring-indigo-500/20"
              />
              <button
                onClick={() => onSaveApiKey(keyDraft)}
                className="rounded-md bg-indigo-500 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-indigo-400 active:scale-[0.98]"
              >
                Save
              </button>
            </div>

            <label className="flex cursor-pointer items-center justify-between text-[12px] text-zinc-300">
              <span>Act on my PC (desktop tools + web lookup)</span>
              <button
                type="button"
                role="switch"
                aria-checked={actOnPc}
                onClick={() => onActOnPcChange(!actOnPc)}
                className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                  actOnPc ? "bg-amber-600" : "bg-white/10"
                }`}
              >
                <span
                  aria-hidden
                  className={`pointer-events-none absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-white shadow transition-transform ${
                    actOnPc ? "translate-x-4" : "translate-x-0"
                  }`}
                />
              </button>
            </label>
            {actOnPc && (
              <p className="text-[11px] leading-relaxed text-amber-200/80">
                The assistant can drive your session: apps, volume, brightness, shell links, light
                web search, and more. Mass window close still needs an explicit confirmation flag.
                Blocked: javascript/vbscript/data URLs. It cannot take remote control beyond these
                tools—keep click-through on for games so keys go to the game.
              </p>
            )}

            <label className="flex cursor-pointer items-center justify-between text-[12px] text-zinc-300">
              <span>Send screen image with each message</span>
              <button
                type="button"
                role="switch"
                aria-checked={sendScreenImage}
                onClick={() => onSendScreenImageChange(!sendScreenImage)}
                className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                  sendScreenImage ? "bg-indigo-500" : "bg-white/10"
                }`}
              >
                <span
                  aria-hidden
                  className={`pointer-events-none absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-white shadow transition-transform ${
                    sendScreenImage ? "translate-x-4" : "translate-x-0"
                  }`}
                />
              </button>
            </label>

            <label className="flex cursor-pointer items-center justify-between text-[12px] text-zinc-300">
              <span>Launch at startup</span>
              <button
                type="button"
                role="switch"
                aria-checked={launchAtStartup}
                onClick={() => setLaunchAtStartup((v) => !v)}
                className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                  launchAtStartup ? "bg-indigo-500" : "bg-white/10"
                }`}
              >
                <span
                  aria-hidden
                  className={`pointer-events-none absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-white shadow transition-transform ${
                    launchAtStartup ? "translate-x-4" : "translate-x-0"
                  }`}
                />
              </button>
            </label>
          </div>
        </div>
      </div>

      {/* Context preview */}
      {screenContext && (
        <div className="border-b border-white/5 bg-white/[0.02] px-3 py-2">
          <button
            onClick={() => setContextExpanded((v) => !v)}
            className="flex w-full items-center justify-between text-left"
          >
            <div className="flex min-w-0 items-center gap-2">
              <div className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.6)]" />
              <span className="truncate text-[11px] font-medium text-zinc-300">
                {screenContext.monitor_name || "Monitor"}
              </span>
              <span className="truncate text-[11px] text-zinc-500">
                · {screenContext.process_name || "—"}
              </span>
              <span className="truncate text-[11px] text-zinc-500">
                · {screenContext.window_title || "—"}
              </span>
            </div>
            <ChevronDown
              className={`h-3.5 w-3.5 shrink-0 text-zinc-500 transition-transform ${
                contextExpanded ? "rotate-180" : ""
              }`}
            />
          </button>
          {contextExpanded && (
            <div className="mt-2 space-y-2">
              {screenContext.screenshot_base64.length > 0 && screenContext.screenshot_mime && (
                <div className="overflow-hidden rounded-md border border-white/5 bg-black/30">
                  <img
                    src={`data:${screenContext.screenshot_mime};base64,${screenContext.screenshot_base64}`}
                    alt="Captured monitor preview"
                    className="max-h-40 w-full object-contain object-top"
                  />
                </div>
              )}
              <pre className="max-h-32 overflow-auto whitespace-pre-wrap rounded-md border border-white/5 bg-black/30 p-2 text-[11px] leading-relaxed text-zinc-400">
                {screenContext.visible_text || "(no captured text)"}
              </pre>
            </div>
          )}
        </div>
      )}

      {/* Agent tool log */}
      {actOnPc && agentSteps.length > 0 && (
        <div className="max-h-24 shrink-0 overflow-y-auto border-b border-white/5 bg-amber-950/20 px-3 py-2">
          <div className="mb-1 text-[10px] font-medium uppercase tracking-wide text-amber-400/90">
            Actions
          </div>
          <ul className="space-y-0.5 font-mono text-[10px] text-amber-100/90">
            {agentSteps.map((s, i) => (
              <li key={i} className="truncate">
                {s}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Messages */}
      <div ref={scrollRef} className="flex-1 overflow-y-auto px-3 py-4">
        {messages.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center text-center">
            <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-2xl bg-gradient-to-br from-indigo-500/20 to-fuchsia-500/20 ring-1 ring-white/10">
              <Sparkles className="h-5 w-5 text-indigo-300" />
            </div>
            <h3 className="text-[15px] font-medium text-zinc-200">
              What can I help with?
            </h3>
            <p className="mt-1 text-[12px] text-zinc-500">
              Press{" "}
              <kbd className="rounded border border-white/10 bg-white/5 px-1.5 py-0.5 font-mono text-[10px] text-zinc-300">
                ⌘ ⇧ Space
              </kbd>{" "}
              to summon
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            {messages.map((m) => (
              <div
                key={m.id}
                className={`flex ${
                  m.role === "user" ? "justify-end" : "justify-start"
                }`}
              >
                <div
                  className={`max-w-[85%] rounded-2xl px-3 py-2 text-[13px] leading-relaxed ${
                    m.role === "user"
                      ? "bg-indigo-500 text-white shadow-[0_4px_14px_rgba(99,102,241,0.35)]"
                      : "bg-white/[0.06] text-zinc-100 ring-1 ring-white/5"
                  }`}
                >
                  {m.role === "assistant" && m.content === "" ? (
                    <TypingDots />
                  ) : (
                    <span className="whitespace-pre-wrap break-words">
                      {m.content}
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Input */}
      <div className="border-t border-white/5 bg-black/20 p-2.5">
        <div className="flex items-end gap-2 rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-2 transition focus-within:border-indigo-400/50 focus-within:ring-2 focus-within:ring-indigo-500/15">
          <textarea
            ref={taRef}
            rows={1}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Ask anything…"
            className="flex-1 resize-none bg-transparent text-[13px] leading-6 text-zinc-100 placeholder:text-zinc-500 outline-none"
            style={{ maxHeight: 24 * 3 + 16 }}
          />
          <button
            onClick={send}
            disabled={!input.trim() || streaming}
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-indigo-500 text-white shadow transition enabled:hover:bg-indigo-400 disabled:cursor-not-allowed disabled:bg-white/10 disabled:text-zinc-500"
          >
            {streaming ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <ArrowUp className="h-3.5 w-3.5" strokeWidth={2.5} />
            )}
          </button>
        </div>
      </div>
    </div>
  );
}

function IconBtn({
  children,
  onClick,
  title,
  active,
}: {
  children: React.ReactNode;
  onClick: () => void;
  title: string;
  active?: boolean;
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      className={`flex h-7 w-7 items-center justify-center rounded-md text-zinc-400 transition hover:bg-white/10 hover:text-zinc-100 ${
        active ? "bg-white/10 text-zinc-100" : ""
      }`}
    >
      {children}
    </button>
  );
}

function TypingDots() {
  return (
    <span className="inline-flex items-center gap-1 py-1">
      {[0, 1, 2].map((i) => (
        <span
          key={i}
          className="h-1.5 w-1.5 animate-bounce rounded-full bg-zinc-400"
          style={{ animationDelay: `${i * 120}ms` }}
        />
      ))}
    </span>
  );
}
