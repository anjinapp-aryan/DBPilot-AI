/**
 * Hands a message the user just submitted from the home page to the chat page.
 *
 * Held in memory only, never in the URL: opening, reloading or sharing a link
 * cannot send anything to the AI.
 */
let pending: string | null = null;

export function setPendingMessage(text: string): void {
  pending = text;
}

/** Returns the message once, then forgets it. */
export function takePendingMessage(): string | null {
  const text = pending;
  pending = null;
  return text;
}
