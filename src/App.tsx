import { useState, useEffect, useCallback } from "react";
import { listen } from "@tauri-apps/api/event";
import { OverlayPanel } from "./components/OverlayPanel";
import { useAI } from "./hooks/useAI";
import { useScreenContext } from "./hooks/useScreenContext";

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  timestamp: number;
}

export interface ScreenContext {
  window_title: string;
  process_name: string;
  visible_text: string;
  timestamp: number;
  monitor_name: string;
  screenshot_mime: string;
  screenshot_base64: string;
}

export type AiProvider = "openai" | "gemini";

export default function App() {
  const [isVisible, setIsVisible] = useState(true);
  const [messages, setMessages] = useState<Message[]>([]);
  const [screenContext, setScreenContext] = useState<ScreenContext | null>(null);
  const [provider, setProvider] = useState<AiProvider>(
    () => (localStorage.getItem("ai_provider") as AiProvider) || "openai"
  );
  const [apiKey, setApiKey] = useState(
    () => localStorage.getItem(`${provider}_api_key`) || ""
  );
  const [showSettings, setShowSettings] = useState(false);

  useEffect(() => {
    const unlisten = listen("overlay-activated", () => {
      setIsVisible(true);
    });
    return () => {
      unlisten.then((fn) => fn());
    };
  }, []);

  useEffect(() => {
    const stored = localStorage.getItem(`${provider}_api_key`) || "";
    setApiKey(stored);
  }, [provider]);

  const appendMessage = useCallback((msg: Message) => {
    setMessages((prev) => [...prev, msg]);
  }, []);

  const updateLastAssistantMessage = useCallback((content: string) => {
    setMessages((prev) => {
      const updated = [...prev];
      for (let i = updated.length - 1; i >= 0; i--) {
        if (updated[i].role === "assistant") {
          updated[i] = { ...updated[i], content };
          break;
        }
      }
      return updated;
    });
  }, []);

  const [sendScreenImage, setSendScreenImage] = useState(
    () => localStorage.getItem("send_screen_image") !== "0"
  );

  const [actOnPc, setActOnPc] = useState(() => localStorage.getItem("act_on_pc") === "1");
  const [agentSteps, setAgentSteps] = useState<string[]>([]);

  const appendAgentStep = useCallback((tool: string, detail: string) => {
    const line = `${tool}: ${detail}`;
    setAgentSteps((prev) => [...prev, line]);
  }, []);

  const { sendMessage } = useAI({
    apiKey,
    provider,
    sendScreenImage,
    actOnPc,
    onAddMessage: appendMessage,
    onUpdateLastAssistant: updateLastAssistantMessage,
    onAgentStep: actOnPc ? appendAgentStep : undefined,
  });

  const { captureContext } = useScreenContext();

  // Panel calls this only with user messages (typed `role: "user"`).
  // We append the user message immediately, then capture context and
  // hand off to useAI, which appends the assistant placeholder and streams.
  const handleUserMessage = useCallback(
    async (msg: { id: string; role: "user"; content: string; timestamp: number }) => {
      appendMessage(msg);
      setAgentSteps([]);
      const ctx = await captureContext();
      if (ctx) setScreenContext(ctx);
      await sendMessage(msg.content, ctx);
    },
    [appendMessage, captureContext, sendMessage]
  );

  const persistSendScreenImage = useCallback((value: boolean) => {
    setSendScreenImage(value);
    localStorage.setItem("send_screen_image", value ? "1" : "0");
  }, []);

  const persistActOnPc = useCallback((value: boolean) => {
    setActOnPc(value);
    localStorage.setItem("act_on_pc", value ? "1" : "0");
  }, []);

  const clearMessages = useCallback(() => {
    setMessages([]);
    setScreenContext(null);
    setAgentSteps([]);
  }, []);

  const saveApiKey = useCallback(
    (key: string) => {
      setApiKey(key);
      localStorage.setItem(`${provider}_api_key`, key);
    },
    [provider]
  );

  const changeProvider = useCallback((p: AiProvider) => {
    setProvider(p);
    localStorage.setItem("ai_provider", p);
  }, []);

  if (!isVisible) return null;

  return (
    <OverlayPanel
      messages={messages}
      screenContext={screenContext}
      apiKey={apiKey}
      provider={provider}
      showSettings={showSettings}
      sendScreenImage={sendScreenImage}
      actOnPc={actOnPc}
      agentSteps={agentSteps}
      onSendScreenImageChange={persistSendScreenImage}
      onActOnPcChange={persistActOnPc}
      onToggleSettings={() => setShowSettings((v) => !v)}
      onSaveApiKey={saveApiKey}
      onChangeProvider={changeProvider}
      onAddMessage={handleUserMessage}
      onUpdateLastAssistant={updateLastAssistantMessage}
      onSetScreenContext={setScreenContext}
      onClear={clearMessages}
      onClose={() => setIsVisible(false)}
    />
  );
}
