import { useRef, useEffect, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { invoke } from "@tauri-apps/api/core";
import type { Message, ScreenContext } from "../App";
import { ChatMessage } from "./ChatMessage";
import { ContextPreview } from "./ContextPreview";
import { InputBar } from "./InputBar";
import { useAI } from "../hooks/useAI";
import { useScreenContext } from "../hooks/useScreenContext";

interface Props {
  messages: Message[];
  screenContext: ScreenContext | null;
  apiKey: string;
  showSettings: boolean;
  onToggleSettings: () => void;
  onSaveApiKey: (key: string) => void;
  onAddMessage: (msg: Message) => void;
  onUpdateLastAssistant: (content: string) => void;
  onSetScreenContext: (ctx: ScreenContext) => void;
  onClear: () => void;
  onClose: () => void;
}

export function OverlayPanel({
  messages,
  screenContext,
  apiKey,
  showSettings,
  onToggleSettings,
  onSaveApiKey,
  onAddMessage,
  onUpdateLastAssistant,
  onSetScreenContext,
  onClear,
  onClose,
}: Props) {
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const [apiKeyInput, setApiKeyInput] = useState(apiKey);
  const [autostart, setAutostart] = useState(false);
  const { sendMessage, isStreaming } = useAI({
    apiKey,
    onAddMessage,
    onUpdateLastAssistant,
  });
  const { captureContext } = useScreenContext();

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  useEffect(() => {
    invoke<boolean>("get_autostart").then(setAutostart).catch(() => {});
  }, []);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        handleClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const handleSend = async (text: string) => {
    let ctx = screenContext;
    if (!ctx) {
      ctx = await captureContext();
      if (ctx) onSetScreenContext(ctx);
    }

    onAddMessage({
      id: crypto.randomUUID(),
      role: "user",
      content: text,
      timestamp: Date.now(),
    });

    await sendMessage(text, ctx);
  };

  const handleDrag = async (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest("[data-no-drag]")) return;
    await getCurrentWindow().startDragging();
  };

  const handleClose = async () => {
    await getCurrentWindow().hide();
    onClose();
  };

  const handleAutostartToggle = async () => {
    const newValue = !autostart;
    try {
      await invoke("set_autostart", { enabled: newValue });
      setAutostart(newValue);
    } catch (err) {
      console.error("Failed to set autostart:", err);
    }
  };

  return (
    <AnimatePresence>
      <motion.div
        initial={{ opacity: 0, x: -20 }}
        animate={{ opacity: 1, x: 0 }}
        exit={{ opacity: 0, x: -20 }}
        transition={{ duration: 0.2, ease: "easeOut" }}
        className="h-full flex flex-col rounded-xl overflow-hidden"
        style={{
          background: "var(--overlay-bg)",
          border: "1px solid var(--overlay-border)",
          backdropFilter: "blur(20px)",
          WebkitBackdropFilter: "blur(20px)",
        }}
      >
        {/* Title bar / drag handle */}
        <div
          onMouseDown={handleDrag}
          className="flex items-center justify-between px-3 py-2 cursor-grab active:cursor-grabbing select-none shrink-0"
          style={{ borderBottom: "1px solid var(--overlay-border)" }}
        >
          <div className="flex items-center gap-2">
            <div
              className="w-2.5 h-2.5 rounded-full"
              style={{ background: "var(--accent)" }}
            />
            <span
              className="text-xs font-medium tracking-wide"
              style={{ color: "var(--text-secondary)" }}
            >
              AI OVERLAY
            </span>
          </div>
          <div className="flex items-center gap-1" data-no-drag>
            <button
              onClick={onClear}
              className="p-1.5 rounded-md text-xs transition-colors hover:bg-white/10"
              style={{ color: "var(--text-secondary)" }}
              title="Clear chat"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M3 6h18M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6m3 0V4a2 2 0 012-2h4a2 2 0 012 2v2" />
              </svg>
            </button>
            <button
              onClick={onToggleSettings}
              className="p-1.5 rounded-md text-xs transition-colors hover:bg-white/10"
              style={{ color: showSettings ? "var(--accent)" : "var(--text-secondary)" }}
              title="Settings"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <circle cx="12" cy="12" r="3" />
                <path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 010 2.83 2 2 0 01-2.83 0l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-4 0v-.09A1.65 1.65 0 009 19.4a1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83-2.83l.06-.06A1.65 1.65 0 004.68 15a1.65 1.65 0 00-1.51-1H3a2 2 0 010-4h.09A1.65 1.65 0 004.6 9a1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 012.83-2.83l.06.06A1.65 1.65 0 009 4.68a1.65 1.65 0 001-1.51V3a2 2 0 014 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 2.83l-.06.06A1.65 1.65 0 0019.4 9a1.65 1.65 0 001.51 1H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z" />
              </svg>
            </button>
            <button
              onClick={handleClose}
              className="p-1.5 rounded-md text-xs transition-colors hover:bg-red-500/20 hover:text-red-400"
              style={{ color: "var(--text-secondary)" }}
              title="Hide (Ctrl+Space or Esc)"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M18 6L6 18M6 6l12 12" />
              </svg>
            </button>
          </div>
        </div>

        {/* Settings panel */}
        <AnimatePresence>
          {showSettings && (
            <motion.div
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: "auto", opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              className="overflow-hidden shrink-0"
              style={{ borderBottom: "1px solid var(--overlay-border)" }}
            >
              <div className="p-3 space-y-3">
                <div className="space-y-1.5">
                  <label
                    className="text-xs font-medium block"
                    style={{ color: "var(--text-secondary)" }}
                  >
                    OpenAI API Key
                  </label>
                  <div className="flex gap-2">
                    <input
                      type="password"
                      value={apiKeyInput}
                      onChange={(e) => setApiKeyInput(e.target.value)}
                      placeholder="sk-..."
                      className="flex-1 px-2.5 py-1.5 rounded-md text-xs outline-none transition-colors"
                      style={{
                        background: "var(--input-bg)",
                        border: "1px solid var(--overlay-border)",
                        color: "var(--text-primary)",
                      }}
                    />
                    <button
                      onClick={() => onSaveApiKey(apiKeyInput)}
                      className="px-3 py-1.5 rounded-md text-xs font-medium transition-colors"
                      style={{
                        background: "var(--accent)",
                        color: "#fff",
                      }}
                    >
                      Save
                    </button>
                  </div>
                </div>

                <div className="flex items-center justify-between">
                  <span className="text-xs" style={{ color: "var(--text-secondary)" }}>
                    Start with Windows
                  </span>
                  <button
                    onClick={handleAutostartToggle}
                    className="relative w-9 h-5 rounded-full transition-colors"
                    style={{
                      background: autostart ? "var(--accent)" : "var(--input-bg)",
                      border: "1px solid var(--overlay-border)",
                    }}
                  >
                    <div
                      className="absolute top-0.5 w-3.5 h-3.5 rounded-full bg-white transition-transform"
                      style={{
                        transform: autostart ? "translateX(17px)" : "translateX(2px)",
                      }}
                    />
                  </button>
                </div>

                <div className="text-xs pt-1" style={{ color: "var(--text-secondary)", opacity: 0.6 }}>
                  Hotkey: Ctrl+Space | Dismiss: Escape
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Context preview */}
        {screenContext && <ContextPreview context={screenContext} />}

        {/* Messages area */}
        <div
          className="flex-1 overflow-y-auto px-3 py-2 space-y-3"
          style={{ minHeight: 0 }}
        >
          {messages.length === 0 && (
            <div className="flex flex-col items-center justify-center h-full text-center px-4">
              <div
                className="w-10 h-10 rounded-full flex items-center justify-center mb-3"
                style={{ background: "rgba(100, 140, 255, 0.15)" }}
              >
                <svg
                  width="20"
                  height="20"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="var(--accent)"
                  strokeWidth="2"
                >
                  <path d="M12 2a10 10 0 0110 10 10 10 0 01-10 10A10 10 0 012 12 10 10 0 0112 2z" />
                  <path d="M12 16v-4M12 8h.01" />
                </svg>
              </div>
              <p className="text-sm" style={{ color: "var(--text-secondary)" }}>
                Ask anything about what's on your screen
              </p>
              <p
                className="text-xs mt-1"
                style={{ color: "var(--text-secondary)", opacity: 0.6 }}
              >
                Press Ctrl+Space to toggle | Esc to dismiss
              </p>
            </div>
          )}
          {messages.map((msg) => (
            <ChatMessage key={msg.id} message={msg} />
          ))}
          <div ref={messagesEndRef} />
        </div>

        {/* Input bar */}
        <InputBar
          onSend={handleSend}
          isStreaming={isStreaming}
          hasApiKey={!!apiKey}
          onOpenSettings={onToggleSettings}
        />
      </motion.div>
    </AnimatePresence>
  );
}
