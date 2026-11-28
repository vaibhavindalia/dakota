/**
 * Browser-safe relative API base URL.
 * All requests go through the Next.js server-side auth proxy at `/api/[...path]`
 * so API and admin bearer tokens never enter browser JavaScript bundles.
 */
export const API = "";
