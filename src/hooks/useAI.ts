import { useState, useCallback } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { Message, ScreenContext, AiProvider } from "../App";

interface UseAIOptions {
  apiKey: string;
  provider: AiProvider;
  sendScreenImage: boolean;
  onAddMessage: (msg: Message) => void;
  onUpdateLastAssistant: (content: string) => void;
}

export function useAI({
  apiKey,
  provider,
  sendScreenImage,
  onAddMessage,
  onUpdateLastAssistant,
}: UseAIOptions) {
  const [isStreaming, setIsStreaming] = useState(false);

  const sendMessage = useCallback(
    async (prompt: string, context: ScreenContext | null) => {
      if (!apiKey || isStreaming) return;

      setIsStreaming(true);

      const contextText = context
        ? `Monitor: ${context.monitor_name}\nWindow: ${context.window_title}\nApp: ${context.process_name}\n\n${context.visible_text}`
        : "No screen context available.";

      const includeShot =
        sendScreenImage &&
        context &&
        context.screenshot_base64.length > 0 &&
        context.screenshot_mime.length > 0;

      const requestId = crypto.randomUUID();
      let accumulated = "";
      let gotResponse = false;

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
            gotResponse = true;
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
          provider,
          requestId,
          screenshotMime: includeShot ? context!.screenshot_mime : null,
          screenshotBase64: includeShot ? context!.screenshot_base64 : null,
        });
      } catch (err) {
        const errorText = String(err);
        if (!gotResponse) {
          onUpdateLastAssistant(`⚠ ${errorText}`);
        } else {
          onUpdateLastAssistant(accumulated + `\n\n⚠ Stream ended with error: ${errorText}`);
        }
      } finally {
        setIsStreaming(false);
        unlisten();
      }
    },
    [apiKey, provider, sendScreenImage, isStreaming, onAddMessage, onUpdateLastAssistant]
  );

  return { sendMessage, isStreaming };
}
