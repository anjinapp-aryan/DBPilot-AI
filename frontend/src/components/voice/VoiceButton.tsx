"use client";

import { Mic, MicOff } from "lucide-react";
import { type Ref, useEffect, useImperativeHandle, useRef } from "react";

import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useAudioLevel } from "@/hooks/useAudioLevel";
import { useSpeechRecognition } from "@/hooks/useSpeechRecognition";
import { cn } from "@/lib/utils";

import { Waveform } from "./Waveform";

export interface VoiceButtonHandle {
  /** Stop listening and drop anything not yet delivered. */
  cancel: () => void;
}

export interface VoiceButtonProps {
  /** Receives only newly recognised speech, to be appended to what the user has. */
  onTranscript: (segment: string) => void;
  size?: "default" | "lg";
  ref?: Ref<VoiceButtonHandle>;
}

function errorMessage(code: string): string {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "Microphone access is blocked. Allow it in your browser settings, or type instead.";
    case "audio-capture":
      return "No microphone was found. You can type instead.";
    case "network":
      return "Speech recognition needs a network connection. You can type instead.";
    case "no-speech":
      return "No speech was heard. Try again.";
    default:
      return "Voice input stopped unexpectedly. Try again or type instead.";
  }
}

export function VoiceButton({ onTranscript, size = "default", ref }: VoiceButtonProps) {
  const { supported, isListening, transcript, error, start, stop, cancel, reset } =
    useSpeechRecognition();
  const { levels, start: startLevels, stop: stopLevels } = useAudioLevel();

  const deliveredRef = useRef(0);
  const onTranscriptRef = useRef(onTranscript);

  useEffect(() => {
    onTranscriptRef.current = onTranscript;
  }, [onTranscript]);

  // Depends on the transcript alone: a re-render must never re-apply old speech.
  useEffect(() => {
    if (transcript.length < deliveredRef.current) deliveredRef.current = 0;
    const segment = transcript.slice(deliveredRef.current);
    deliveredRef.current = transcript.length;
    if (segment.trim()) onTranscriptRef.current(segment);
  }, [transcript]);

  // Recognition can end by itself (silence, error): release the microphone then too.
  useEffect(() => {
    if (!isListening) stopLevels();
  }, [isListening, stopLevels]);

  useEffect(() => stopLevels, [stopLevels]);

  useImperativeHandle(
    ref,
    () => ({
      cancel: () => {
        deliveredRef.current = 0;
        cancel();
        stopLevels();
      },
    }),
    [cancel, stopLevels],
  );

  const handleClick = () => {
    if (isListening) {
      stop();
      stopLevels();
      return;
    }
    deliveredRef.current = 0;
    reset();
    if (start()) void startLevels().catch(() => undefined);
  };

  const button = (
    <Button
      type="button"
      variant={isListening ? "default" : "secondary"}
      size="icon"
      disabled={!supported}
      onClick={handleClick}
      aria-pressed={isListening}
      aria-label={isListening ? "Stop voice input" : "Start voice input"}
      className={cn(
        "relative rounded-full transition-transform duration-[var(--duration-base)]",
        size === "lg" ? "size-14" : "size-10",
        isListening && "animate-pulse",
      )}
    >
      {supported ? (
        <Mic className={size === "lg" ? "size-6" : "size-4.5"} />
      ) : (
        <MicOff className={size === "lg" ? "size-6" : "size-4.5"} />
      )}
    </Button>
  );

  return (
    <div className="flex items-center gap-2">
      {supported ? (
        button
      ) : (
        <Tooltip>
          <TooltipTrigger asChild>{button}</TooltipTrigger>
          <TooltipContent>
            Voice input isn&apos;t supported in this browser — try Chrome or Edge.
          </TooltipContent>
        </Tooltip>
      )}
      {isListening && <Waveform levels={levels} />}
      {error && !isListening && error !== "aborted" && (
        <p role="alert" className="max-w-56 text-xs text-destructive">
          {errorMessage(error)}
        </p>
      )}
    </div>
  );
}
