import { API_BASE_URL, apiFetch } from "@/lib/api/client";
import type { AiHealth, ChatData } from "@/types/api";

/** Mirrors the backend limit in app/api/ai.py. */
export const MAX_MESSAGE_CHARS = 8000;

export interface ChatRequest {
  message: string;
  /** Selects a server-owned system prompt. */
  mode?: "chat" | "explain_sql";
}

let fallbackSessionId = "";

/** Per-tab identifier for the server's session limit. Not a credential. */
function sessionHeaders(): Record<string, string> {
  fallbackSessionId ||= globalThis.crypto?.randomUUID?.() ?? "";
  return fallbackSessionId ? { "X-Session-ID": fallbackSessionId } : {};
}

export function postChat(payload: ChatRequest): Promise<ChatData> {
  return apiFetch<ChatData>("/api/v1/ai/chat", {
    method: "POST",
    headers: sessionHeaders(),
    body: JSON.stringify(payload),
  });
}

export function getAiHealth(): Promise<AiHealth> {
  return apiFetch<AiHealth>("/api/v1/ai/health");
}

export interface StreamChatHandlers {
  onToken: (token: string) => void;
  onError?: (message: string) => void;
  signal?: AbortSignal;
}

/**
 * Consumes POST /api/v1/ai/chat/stream (SSE-over-fetch, not EventSource,
 * since this is a POST with a body). Falls back to the non-streaming
 * /chat endpoint only when the stream route does not exist. Other failures
 * (rate limit, quota, validation) are reported, never retried, so one
 * message cannot spend the budget twice.
 */
export async function streamChat(
  payload: ChatRequest,
  handlers: StreamChatHandlers,
): Promise<void> {
  const res = await fetch(`${API_BASE_URL}/api/v1/ai/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...sessionHeaders() },
    body: JSON.stringify(payload),
    signal: handlers.signal,
  });

  if (!res.ok && res.status !== 404 && res.status !== 405) {
    const body = await res.json().catch(() => null);
    handlers.onError?.(body?.error?.message ?? "The request failed. Please try again.");
    return;
  }

  if (!res.ok || !res.body) {
    const data = await postChat(payload);
    handlers.onToken(data.response);
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  // The server ends every whole answer with [DONE] or an error frame.
  let complete = false;

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";

    for (const frame of frames) {
      if (frame.startsWith("event: error")) {
        const dataLine = frame.split("\n").find((l) => l.startsWith("data: "));
        const message = dataLine ? JSON.parse(dataLine.slice(6)).message : "Stream error";
        handlers.onError?.(message);
        complete = true;
        continue;
      }
      const dataLine = frame.split("\n").find((l) => l.startsWith("data: "));
      if (!dataLine) continue;
      const raw = dataLine.slice(6);
      if (raw === "[DONE]") {
        complete = true;
        continue;
      }
      const parsed = JSON.parse(raw) as { token: string };
      handlers.onToken(parsed.token);
    }
  }

  if (!complete) throw new Error("The response was cut off.");
}
