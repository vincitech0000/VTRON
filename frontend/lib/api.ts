const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

let refreshInFlight: Promise<boolean> | null = null;

export function storeAuthTokens(tokens: { access_token?: string; refresh_token?: string }) {
  if (typeof window === "undefined") return;
  if (tokens.access_token) localStorage.setItem("vytron_token", tokens.access_token);
  if (tokens.refresh_token) localStorage.setItem("vytron_refresh_token", tokens.refresh_token);
}

export function clearAuthTokens() {
  if (typeof window === "undefined") return;
  localStorage.removeItem("vytron_token");
  localStorage.removeItem("vytron_refresh_token");
}

async function rotateRefreshToken(): Promise<boolean> {
  if (typeof window === "undefined") return false;
  if (refreshInFlight) return refreshInFlight;

  refreshInFlight = (async () => {
    const refreshToken = localStorage.getItem("vytron_refresh_token");
    if (!refreshToken) return false;
    try {
      const response = await fetch(API_BASE + "/v1/auth/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
        cache: "no-store",
      });
      if (!response.ok) {
        clearAuthTokens();
        return false;
      }
      const result = await response.json();
      if (!result.access_token || !result.refresh_token) {
        clearAuthTokens();
        return false;
      }
      storeAuthTokens(result);
      return true;
    } catch {
      // Do not erase credentials for a transient network outage.
      return false;
    }
  })();

  try {
    return await refreshInFlight;
  } finally {
    refreshInFlight = null;
  }
}

export async function apiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers || {});
  const token = typeof window !== "undefined" ? localStorage.getItem("vytron_token") : null;
  if (token) headers.set("Authorization", "Bearer " + token);

  const first = await fetch(input, { ...init, headers });
  const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
  const isAuthFlow = /\/auth\/(login|verify-otp|signup|signup\/verify|refresh)/.test(url);
  if (first.status !== 401 || isAuthFlow || typeof window === "undefined") return first;

  const refreshed = await rotateRefreshToken();
  if (!refreshed) return first;

  const retryHeaders = new Headers(init.headers || {});
  const nextToken = localStorage.getItem("vytron_token");
  if (nextToken) retryHeaders.set("Authorization", "Bearer " + nextToken);
  const retry = await fetch(input, { ...init, headers: retryHeaders });
  if (retry.status === 401) clearAuthTokens();
  return retry;
}


export async function logoutApi() {
  try {
    await apiFetch(API_BASE + "/v1/auth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    });
  } finally {
    clearAuthTokens();
  }
}
