import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ProviderStatusList } from "./ProviderStatusList";

afterEach(() => vi.unstubAllGlobals());

it("shows availability only, from the public health endpoint", async () => {
  const fetchMock = vi.fn(async () => Response.json({ success: true, data: { status: "UP" } }));
  vi.stubGlobal("fetch", fetchMock);

  render(
    <QueryClientProvider client={new QueryClient()}>
      <ProviderStatusList />
    </QueryClientProvider>,
  );

  expect(await screen.findByText("AI assistant available")).toBeInTheDocument();
  expect(fetchMock.mock.calls[0]).toEqual([
    expect.stringMatching(/\/api\/v1\/ai\/health$/),
    expect.anything(),
  ]);
});
