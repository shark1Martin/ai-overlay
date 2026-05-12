import { motion } from "framer-motion";
import type { Message } from "../App";

interface Props {
  message: Message;
}

export function ChatMessage({ message }: Props) {
  const isUser = message.role === "user";

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.15 }}
      className={`flex ${isUser ? "justify-end" : "justify-start"}`}
    >
      <div
        className="max-w-[85%] rounded-lg px-3 py-2 text-sm leading-relaxed"
        style={{
          background: isUser ? "var(--accent)" : "var(--input-bg)",
          color: isUser ? "#fff" : "var(--text-primary)",
          border: isUser ? "none" : "1px solid var(--overlay-border)",
        }}
      >
        <pre className="whitespace-pre-wrap font-[inherit] m-0">
          {message.content}
          {!isUser && message.content === "" && (
            <span className="inline-block w-2 h-4 bg-current animate-pulse" />
          )}
        </pre>
      </div>
    </motion.div>
  );
}
