"use client";

import { useQuery } from "@tanstack/react-query";
import { CircleDot } from "lucide-react";

import { Skeleton } from "@/components/ui/skeleton";
import { getAiHealth } from "@/lib/api/ai";
import { cn } from "@/lib/utils";

/** Availability only: which providers are behind the gateway is not public. */
export function ProviderStatusList() {
  const { data, isLoading, isError } = useQuery({
    queryKey: ["ai-health"],
    queryFn: getAiHealth,
    refetchInterval: 30_000,
  });

  if (isLoading) {
    return <Skeleton className="h-9 w-full rounded-lg" />;
  }

  if (isError || !data) {
    return <p className="text-sm text-muted-foreground">Couldn&apos;t reach the backend.</p>;
  }

  const up = data.status === "UP";

  return (
    <p className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm">
      <CircleDot className={cn("size-3.5", up ? "text-success" : "text-danger")} />
      {up ? "AI assistant available" : "AI assistant unavailable"}
    </p>
  );
}
