"use client";

import { useRouter } from "next/navigation";

import { setPendingMessage } from "@/lib/chat/pendingMessage";

import { PromptChips } from "./PromptChips";

export function PromptChipsSection() {
  const router = useRouter();

  return (
    <PromptChips
      onSelect={(prompt) => {
        setPendingMessage(prompt);
        router.push("/chat");
      }}
    />
  );
}
