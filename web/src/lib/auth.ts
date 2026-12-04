/**
 * Better Auth client (Neon Auth).
 *
 * Auth runs as its own service on its own domain, so its session cookie is not sent to our
 * API. The API verifies a JWT instead, and this module is responsible for obtaining one:
 * Better Auth's `/token` endpoint exchanges the session for a short-lived JWT that we cache
 * in memory and attach as a bearer token.
 *
 * Cached in memory rather than localStorage on purpose — a token in localStorage is
 * readable by any script on the page, and this one is only needed for the life of the tab.
 */
import { createAuthClient } from 'better-auth/react';

const baseURL = import.meta.env.VITE_BETTER_AUTH_URL || window.location.origin;

export const authClient = createAuthClient({ baseURL });

export const { signIn, signUp, useSession } = authClient;

type CachedToken = { value: string; expiresAt: number };

let cached: CachedToken | null = null;
let inFlight: Promise<string> | null = null;

// Refreshed a little before expiry so a request never races the boundary.
const REFRESH_MARGIN_MS = 60_000;
const ASSUMED_LIFETIME_MS = 15 * 60_000;

function readExpiry(jwt: string): number {
  try {
    const [, payload] = jwt.split('.');
    const claims = JSON.parse(atob(payload.replace(/-/g, '+').replace(/_/g, '/')));
    if (typeof claims.exp === 'number') return claims.exp * 1000;
  } catch {
    /* fall through to the assumed lifetime */
  }
  return Date.now() + ASSUMED_LIFETIME_MS;
}

async function fetchToken(): Promise<string> {
  let response: Response;
  try {
    response = await fetch(`${baseURL.replace(/\/$/, '')}/token`, {
      credentials: 'include',
    });
  } catch {
    // The auth service lives on another origin, and a browser that blocks the cross-site
    // request (a shield, an extension, an offline auth host) rejects this fetch outright.
    // That is "no session", not an error: a public call must go on without a token, and a
    // private one gets its 401 from the API, which the app already handles.
    return '';
  }
  if (!response.ok) return '';

  const body = await response.json().catch(() => ({}));
  const token: string = body.token || body.jwt || '';
  if (token) cached = { value: token, expiresAt: readExpiry(token) };
  return token;
}

/**
 * A valid bearer token for the API, or "" when signed out.
 *
 * Concurrent callers share one request: on a page that fires several API calls at once,
 * independent fetches would otherwise stampede the auth service on first load.
 */
export async function getSessionToken(): Promise<string> {
  if (cached && cached.expiresAt - REFRESH_MARGIN_MS > Date.now()) {
    return cached.value;
  }
  if (!inFlight) {
    inFlight = fetchToken().finally(() => {
      inFlight = null;
    });
  }
  return inFlight;
}

export async function signOut(): Promise<void> {
  cached = null;
  await authClient.signOut();
}

/** Drop the cached token, so the next request re-reads the session. */
export function clearSessionToken(): void {
  cached = null;
}
