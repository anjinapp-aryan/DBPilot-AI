import { afterEach, describe, expect, it, vi } from "vitest";

import { streamChat } from "../ai";

describe("streamChat", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reports a rate limit once instead of retrying", async () => {
    const body = JSON.stringify({ success: false, error: { message: "Too many requests." } });
    const fetchMock = vi.fn().mockResolvedValue(new Response(body, { status: 429 }));
    vi.stubGlobal("fetch", fetchMock);
    const onError = vi.fn();

    await streamChat({ message: "hi" }, { onToken: vi.fn(), onError });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledWith("Too many requests.");
  });
});
