import { useState, useCallback } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { Message, ScreenContext, AiProvider } from "../App";

interface UseAIOptions {
  apiKey: string;
  provider: AiProvider;
  sendScreenImage: boolean;
  actOnPc: boolean;
  onAddMessage: (msg: Message) => void;
  onUpdateLastAssistant: (content: string) => void;
  onAgentStep?: (tool: string, detail: string) => void;
}

export function useAI({
  apiKey,
  provider,
  sendScreenImage,
  actOnPc,
  onAddMessage,
  onUpdateLastAssistant,
  onAgentStep,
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

      const unlistenStep =
        actOnPc && onAgentStep
          ? await listen<{ tool?: string; detail?: string }>(
              `agent-step-${requestId}`,
              (event) => {
                const t = event.payload.tool ?? "?";
                const d = event.payload.detail ?? "";
                onAgentStep(t, d);
              }
            )
          : null;

      try {
        if (actOnPc) {
          await invoke("run_agent_task_cmd", {
            apiKey,
            context: contextText,
            prompt,
            provider,
            requestId,
            screenshotMime: includeShot ? context!.screenshot_mime : null,
            screenshotBase64: includeShot ? context!.screenshot_base64 : null,
            allowComputerControl: true,
          });
        } else {
          await invoke("ask_ai_stream", {
            apiKey,
            context: contextText,
            prompt,
            provider,
            requestId,
            screenshotMime: includeShot ? context!.screenshot_mime : null,
            screenshotBase64: includeShot ? context!.screenshot_base64 : null,
          });
        }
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
        if (unlistenStep) unlistenStep();
      }
    },
    [
      apiKey,
      provider,
      sendScreenImage,
      actOnPc,
      isStreaming,
      onAddMessage,
      onUpdateLastAssistant,
      onAgentStep,
    ]
  );

  return { sendMessage, isStreaming };
}
