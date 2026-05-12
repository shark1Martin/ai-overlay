import { useCallback } from "react";
import { invoke } from "@tauri-apps/api/core";
import type { ScreenContext } from "../App";

export function useScreenContext() {
  const captureContext = useCallback(async (): Promise<ScreenContext | null> => {
    try {
      const context = await invoke<ScreenContext>("capture_screen_context");
      return context;
    } catch (err) {
      console.error("Failed to capture screen context:", err);
      return null;
    }
  }, []);

  return { captureContext };
}
