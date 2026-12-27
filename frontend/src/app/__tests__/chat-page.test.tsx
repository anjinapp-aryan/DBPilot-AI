import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const navigation = vi.hoisted(() => ({ query: "", push: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: navigation.push }),
  useSearchParams: () => new URLSearchParams(navigation.query),
}));

import ChatPage from "@/app/(shell)/chat/page";
import { ConversationalInput } from "@/components/home/ConversationalInput";
import { PromptChipsSection } from "@/components/home/PromptChipsSection";
import { TooltipProvider } from "@/components/ui/tooltip";
import { takePendingMessage } from "@/lib/chat/pendingMessage";

const fetchMock = vi.fn(async () => new Response("data: [DONE]\n\n"));

function renderChat() {
  return render(
    <StrictMode>
      <TooltipProvider>
        <ChatPage />
      </TooltipProvider>
    </StrictMode>,
  );
}

const input = () => screen.getByRole("textbox", { name: /message dbpilot ai/i });

function sentBodies() {
  return (fetchMock.mock.calls as unknown as [string, RequestInit][]).map(([url, init]) => ({
    url,
    method: init.method,
    body: JSON.parse(init.body as string),
  }));
}

/** Let effects and any request they start run. */
const settle = () => act(async () => new Promise((resolve) => setTimeout(resolve, 20)));

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  Element.prototype.scrollIntoView = vi.fn();
  navigation.query = "";
  takePendingMessage();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe("chat page never sends on its own", () => {
  it("page load sends nothing", async () => {
    renderChat();
    await settle();

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("prefetching or server rendering a ?q= link sends nothing", async () => {
    navigation.query = "q=spend%20my%20quota";

    renderToString(<ChatPage />);
    await settle();

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("opening a shared ?q= URL only fills in the box", async () => {
    navigation.query = "q=spend%20my%20quota";

    renderChat();
    await settle();

    expect(input()).toHaveValue("spend my quota");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("explicit submission sends one POST, with the text out of the URL", async () => {
    navigation.query = "q=hello";
    renderChat();

    fireEvent.click(screen.getByRole("button", { name: /send message/i }));
    await settle();

    expect(sentBodies()).toEqual([
      {
        url: expect.stringMatching(/\/api\/v1\/ai\/chat\/stream$/),
        method: "POST",
        body: { message: "hello", mode: "chat" },
      },
    ]);
  });
});

describe("home page submission", () => {
  it.each([
    [
      "typed message",
      () => {
        render(<ConversationalInput />, { wrapper: TooltipProvider });
        fireEvent.change(input(), { target: { value: "hello" } });
        fireEvent.keyDown(input(), { key: "Enter" });
      },
      "hello",
    ],
    [
      "prompt chip",
      () => {
        render(<PromptChipsSection />);
        fireEvent.click(screen.getByText("What can you help me with?"));
      },
      "What can you help me with?",
    ],
  ])("a %s is sent exactly once", async (_name, submit, expected) => {
    submit();
    expect(navigation.push).toHaveBeenCalledWith("/chat");
    cleanup();

    renderChat();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(sentBodies()[0].body.message).toBe(expected);

    cleanup();
    renderChat();
    await settle();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
