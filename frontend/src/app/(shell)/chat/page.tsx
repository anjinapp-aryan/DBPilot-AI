"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect } from "react";

import { ChatInput } from "@/components/chat/ChatInput";
import { FollowUpSuggestions } from "@/components/chat/FollowUpSuggestions";
import { MessageList } from "@/components/chat/MessageList";
import { useChat } from "@/components/chat/useChat";
import { MAX_MESSAGE_CHARS } from "@/lib/api/ai";
import { takePendingMessage } from "@/lib/chat/pendingMessage";

function ChatPageInner() {
  const { messages, sendMessage, regenerate, explain } = useChat();
  const searchParams = useSearchParams();
  // A link may prefill the box, but only the user can send it.
  const draft = (searchParams.get("q") ?? "").slice(0, MAX_MESSAGE_CHARS);

  useEffect(() => {
    const submitted = takePendingMessage();
    if (submitted) sendMessage(submitted);
  }, [sendMessage]);

  const lastMessage = messages[messages.length - 1];
  const showFollowUps =
    lastMessage?.role === "assistant" && !lastMessage.streaming && lastMessage.content;

  return (
    <div className="flex h-full flex-col">
      {messages.length === 0 ? (
        <div className="flex flex-1 items-center justify-center px-6 text-center text-muted-foreground">
          <p>Start a conversation about your database.</p>
        </div>
      ) : (
        <MessageList messages={messages} onRegenerate={regenerate} onExplain={explain} />
      )}
      {showFollowUps && <FollowUpSuggestions onSelect={sendMessage} />}
      <ChatInput key={draft} initialValue={draft} onSend={sendMessage} />
    </div>
  );
}

export default function ChatPage() {
  return (
    <Suspense fallback={null}>
      <ChatPageInner />
    </Suspense>
  );
}
