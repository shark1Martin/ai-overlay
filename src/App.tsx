import { useState, useEffect, useCallback } from "react";
import { listen } from "@tauri-apps/api/event";
import { OverlayPanel } from "./components/OverlayPanel";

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
}

export default function App() {
  const [isVisible, setIsVisible] = useState(true);
  const [messages, setMessages] = useState<Message[]>([]);
  const [screenContext, setScreenContext] = useState<ScreenContext | null>(null);
  const [apiKey, setApiKey] = useState(() => localStorage.getItem("openai_api_key") || "");
  const [showSettings, setShowSettings] = useState(false);

  useEffect(() => {
    const unlisten = listen("overlay-activated", () => {
      setIsVisible(true);
    });
    return () => {
      unlisten.then((fn) => fn());
    };
  }, []);

  const addMessage = useCallback((msg: Message) => {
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

  const clearMessages = useCallback(() => {
    setMessages([]);
    setScreenContext(null);
  }, []);

  const saveApiKey = useCallback((key: string) => {
    setApiKey(key);
    localStorage.setItem("openai_api_key", key);
  }, []);

  if (!isVisible) return null;

  return (
    <OverlayPanel
      messages={messages}
      screenContext={screenContext}
      apiKey={apiKey}
      showSettings={showSettings}
      onToggleSettings={() => setShowSettings((v) => !v)}
      onSaveApiKey={saveApiKey}
      onAddMessage={addMessage}
      onUpdateLastAssistant={updateLastAssistantMessage}
      onSetScreenContext={setScreenContext}
      onClear={clearMessages}
      onClose={() => setIsVisible(false)}
    />
  );
}
