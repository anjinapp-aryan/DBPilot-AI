import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatInput } from "@/components/chat/ChatInput";
import { TooltipProvider } from "@/components/ui/tooltip";

class FakeRecognition {
  static instances: FakeRecognition[] = [];
  continuous = false;
  interimResults = false;
  lang = "en-US";
  start = vi.fn();
  stop = vi.fn();
  onresult: ((event: unknown) => void) | null = null;
  onerror: ((event: { error: string }) => void) | null = null;
  onend: (() => void) | null = null;

  constructor() {
    FakeRecognition.instances.push(this);
  }

  say(text: string) {
    const result = Object.assign([{ transcript: text }], { isFinal: true });
    act(() => this.onresult?.({ resultIndex: 0, results: [result] }));
  }
}

const input = () => screen.getByLabelText("Message DBPilot AI") as HTMLTextAreaElement;

function startListening() {
  fireEvent.click(screen.getByLabelText("Start voice input"));
  return FakeRecognition.instances.at(-1)!;
}

function renderInput(onSend = vi.fn()) {
  render(
    <TooltipProvider>
      <ChatInput onSend={onSend} />
    </TooltipProvider>,
  );
  return onSend;
}

describe("voice input", () => {
  beforeEach(() => {
    FakeRecognition.instances = [];
    Object.assign(window, { SpeechRecognition: FakeRecognition });
  });

  afterEach(() => {
    cleanup();
    Reflect.deleteProperty(window, "SpeechRecognition");
  });

  it("appends new speech without overwriting a manual edit", () => {
    renderInput();
    const recognition = startListening();
    recognition.say("show all user");
    fireEvent.change(input(), { target: { value: "show all users" } });
    expect(input().value).toBe("show all users");

    recognition.say(" sorted by name");
    expect(input().value).toBe("show all users sorted by name");
  });

  it("does not restore the transcript after sending", () => {
    const onSend = renderInput();
    const recognition = startListening();
    recognition.say("count the orders");
    fireEvent.click(screen.getByLabelText("Send message"));

    expect(onSend).toHaveBeenCalledWith("count the orders");
    expect(recognition.stop).toHaveBeenCalled();
    expect(recognition.onresult).toBeNull();
    expect(input().value).toBe("");
    fireEvent.change(input(), { target: { value: "next" } });
    expect(input().value).toBe("next");
  });

  it("tells the user when microphone access is denied", () => {
    renderInput();
    const recognition = startListening();
    act(() => recognition.onerror?.({ error: "not-allowed" }));

    expect(screen.getByRole("alert").textContent).toContain("Microphone access is blocked");
  });
});
