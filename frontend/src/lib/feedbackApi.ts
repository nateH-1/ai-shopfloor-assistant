import { tabFetch } from "./tabSession";

export type Vote = "helpful" | "not_helpful";
export type Feedback = {
  vote: Vote;
  reason: string;
  comment: string;
  updated_at: string;
};
export type FeedbackInput = Pick<Feedback, "vote" | "reason" | "comment">;

export async function rewriteFeedback(messageId: string): Promise<import("./types").ChatResponse> {
  const response = await tabFetch(`/api/feedback/${encodeURIComponent(messageId)}`, {
    method: "POST",
    cache: "no-store",
    // Give the rewrite proxy time to return its own timeout response.
    signal: AbortSignal.timeout(630000),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error ?? "The answer could not be rewritten.");
  return data;
}

export async function requestFeedback(
  messageId: string,
  method: "GET" | "PUT" | "DELETE" = "GET",
  body?: FeedbackInput,
  signal?: AbortSignal,
): Promise<Feedback | null> {
  // All browser feedback calls go through Next.js, not directly to Flask.
  const response = await tabFetch(`/api/feedback/${encodeURIComponent(messageId)}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
    signal: signal ?? AbortSignal.timeout(15000),
  });
  const data = await response.json();
  if (method === "GET" && response.status === 404) return null;
  if (!response.ok) throw new Error(data.error ?? "Feedback could not be saved.");
  return data.feedback;
}
