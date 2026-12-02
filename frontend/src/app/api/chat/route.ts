/**
 * Next.js Route Handler — POST /api/chat
 *
 * Acts as a server-side proxy to the Flask backend.
 * This keeps FLASK_URL out of the browser bundle and avoids CORS issues.
 *
 * ── Environment variables ────────────────────────────────────────────────────
 *   FLASK_URL   Full base URL of your Flask service.
 *              e.g.  http://localhost:5000   or   https://api.yourdomain.com
 *
 * ── Flask endpoint expected ──────────────────────────────────────────────────
 *   POST  {FLASK_URL}/chat
 *   Body: { message: string; history: {role, content}[]; session_id?: string }
 *   200:  { reply: string; session_id?: string; metadata?: { sources: Source[] } }
 */

import { NextRequest, NextResponse } from "next/server";
import { authHeaders } from "@/lib/server/authHeaders";
import { hasForeignOrigin } from "@/lib/server/feedbackIdentity";

const FLASK_URL = process.env.FLASK_URL ?? "http://localhost:5000";

export async function POST(req: NextRequest) {
  if (hasForeignOrigin(req)) {
    return NextResponse.json({ error: "Cross-site chat requests are not allowed." }, { status: 403 });
  }
  try {
    const body = await req.json();

    const upstream = await fetch(`${FLASK_URL}/chat`, {
      method: "POST",
      headers: authHeaders(req, { "Content-Type": "application/json" }),
      body: JSON.stringify(body),
      cache: "no-store",
    });

    const data = await upstream.json();

    return NextResponse.json(data, {
      status: upstream.status, headers: { "Cache-Control": "no-store" },
    });
  } catch (err) {
    console.error("[/api/chat] upstream error:", err);
    return NextResponse.json(
      { error: "Failed to reach the AI backend. Is the Flask server running on port 5000?" },
      { status: 502 }
    );
  }
}
