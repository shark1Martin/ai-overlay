import { useState, useCallback } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { Message, ScreenContext } from "../App";

interface UseAIOptions {
  apiKey: string;
  onAddMessage: (msg: Message) => void;
  onUpdateLastAssistant: (content: string) => void;
}

export function useAI({ apiKey, onAddMessage, onUpdateLastAssistant }: UseAIOptions) {
  const [isStreaming, setIsStreaming] = useState(false);

  const sendMessage = useCallback(
    async (prompt: string, context: ScreenContext | null) => {
      if (!apiKey || isStreaming) return;

      setIsStreaming(true);

      const contextText = context
        ? `Window: ${context.window_title}\nApp: ${context.process_name}\n\n${context.visible_text}`
        : "No screen context available.";

      const requestId = crypto.randomUUID();
      let accumulated = "";

      const assistantMsg: Message = {
        id: crypto.randomUUID(),
        role: "assistant",
        content: "",
        timestamp: Date.now(),
      };
      onAddMessage(assistantMsg);

      const unlisten = await listen<{ token?: string; done?: boolean }>(
        `ai-stream-${requestId}`,
        (event) => {
          if (event.payload.token) {
            accumulated += event.payload.token;
            onUpdateLastAssistant(accumulated);
          }
          if (event.payload.done) {
            setIsStreaming(false);
          }
        }
      );

      try {
        await invoke("ask_ai_stream", {
          apiKey,
          context: contextText,
          prompt,
          requestId,
        });
      } catch (err) {
        const errorText = `Error: ${err}`;
        onUpdateLastAssistant(errorText);
      } finally {
        setIsStreaming(false);
        unlisten();
      }
    },
    [apiKey, isStreaming, onAddMessage, onUpdateLastAssistant]
  );

  return { sendMessage, isStreaming };
}
