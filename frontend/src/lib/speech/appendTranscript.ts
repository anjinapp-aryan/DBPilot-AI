/** Append recognised speech to the user's text without replacing their edits. */
export function appendTranscript(current: string, segment: string): string {
  const separator = current && !/\s$/.test(current) ? " " : "";
  return `${current}${separator}${segment.trim()}`;
}
