import { NextRequest } from "next/server";

export function hasForeignOrigin(req: NextRequest): boolean {
  const origin = req.headers.get("origin");

  return (
    origin !== null &&
    origin !== req.nextUrl.origin &&
    origin !== process.env.APP_ORIGIN
  );
}
