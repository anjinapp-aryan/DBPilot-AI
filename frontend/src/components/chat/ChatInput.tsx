"use client";

import { ArrowUp } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { VoiceButton, type VoiceButtonHandle } from "@/components/voice/VoiceButton";
import { MAX_MESSAGE_CHARS } from "@/lib/api/ai";
import { appendTranscript } from "@/lib/speech/appendTranscript";

export interface ChatInputProps {
  onSend: (text: string) => void;
  disabled?: boolean;
  initialValue?: string;
}

export function ChatInput({ onSend, disabled, initialValue = "" }: ChatInputProps) {
  const [value, setValue] = useState(initialValue);
  const voiceRef = useRef<VoiceButtonHandle>(null);

  const submit = () => {
    const trimmed = value.trim();
    if (!trimmed) return;
    voiceRef.current?.cancel();
    onSend(trimmed);
    setValue("");
  };

  return (
    <div className="border-t border-border bg-surface-0 p-4">
      <div className="glass mx-auto flex max-w-3xl items-end gap-2 rounded-2xl p-3">
        <Textarea
          value={value}
          maxLength={MAX_MESSAGE_CHARS}
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
          placeholder="Message DBPilot AI…"
          rows={1}
          disabled={disabled}
          className="max-h-40 resize-none border-none bg-transparent p-2 text-sm shadow-none focus-visible:ring-0"
          aria-label="Message DBPilot AI"
        />
        <VoiceButton
          ref={voiceRef}
          onTranscript={(segment) => setValue((current) => appendTranscript(current, segment))}
        />
        <Button
          type="button"
          size="icon"
          className="size-9 shrink-0 rounded-full"
          disabled={disabled || !value.trim()}
          onClick={submit}
          aria-label="Send message"
        >
          <ArrowUp className="size-4.5" />
        </Button>
      </div>
    </div>
  );
}
