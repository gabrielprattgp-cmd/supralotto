/**
 * worker/index.js
 *
 * Cloudflare Worker (Static Assets) entry point for SupraLotto.
 *
 * Serves the static frontend (frontend/index.html, config.js,
 * oauth-complete.html, supralotto-admin.html — via the ASSETS binding
 * configured in wrangler.jsonc) and same-origin-proxies /api/* and
 * /auth/* to the Flask backend on Render, so the browser only ever talks
 * to ONE origin. That's what makes the Flask session cookie first-party
 * (instead of cross-site), which is required for "Connected" to survive
 * a full page reload (F5) — cross-site cookies are not reliably kept by
 * modern browsers across a fresh navigation even with SameSite=None;
 * Secure.
 *
 * Routes:
 *   /api/*   -> https://supralotto-cloudflare-staging.epaymenttracker.workers.dev/api/*   (JSON REST API)
 *   /auth/*  -> https://supralotto-cloudflare-staging.epaymenttracker.workers.dev/auth/*  (Google OAuth start + callback)
 *   anything else -> static asset from frontend/ (env.ASSETS)
 *
 * Security / correctness notes:
 *   - BACKEND is a public HTTPS URL, not a secret — already visible in any
 *     browser Network tab. No backend secret (SESSION_SECRET,
 *     GOOGLE_CLIENT_SECRET, TOKEN_ENCRYPTION_KEY, .env contents) passes
 *     through, is stored in, or is readable by this Worker. Those live
 *     only on Render.
 *   - Only /api/* and /auth/* are proxied. backend/, storage/, memory/,
 *     *.py, and .env are not part of the `frontend/` assets directory
 *     (see wrangler.jsonc `assets.directory`) and are never published or
 *     reachable through this Worker, proxied or otherwise.
 *   - redirect: "manual" preserves 3xx responses exactly as the backend
 *     issued them (e.g. Google's own consent-screen redirect, or the
 *     backend's redirect back to /oauth-complete.html) instead of the
 *     Worker silently following them server-side, which would strip the
 *     Set-Cookie the browser needs to receive.
 *   - Every proxied response is forced to Cache-Control: no-store so
 *     Cloudflare's edge/browser cache can never serve a stale "Connected"
 *     status or a stale OAuth redirect to a different visitor.
 *   - Location headers on any redirect response are rewritten so that if
 *     the backend ever redirects to itself (the onrender.com host) the
 *     browser is redirected back to THIS origin instead — keeping OAuth
 *     entirely on the frontend domain. Redirects to a genuinely different
 *     origin (accounts.google.com, during the consent step) are left
 *     untouched.
 */

const BACKEND = "https://supralotto-cloudflare-staging.epaymenttracker.workers.dev";
const BACKEND_HOST = new URL(BACKEND).host;

// HTML pages that open (or ARE) an OAuth popup and need window.opener /
// BroadcastChannel to keep working across the popup's trip to
// accounts.google.com (a different origin) and back. The default COOP
// value browsers increasingly apply is "same-origin", which severs the
// opener relationship the moment the popup navigates cross-origin — THAT
// is what produces the "Cross-Origin-Opener-Policy policy would block the
// window.closed call" console errors and can leave window.opener null when
// oauth-complete.html tries to postMessage back. "same-origin-allow-
// popups" keeps the opener link for popups this origin itself opened,
// while still isolating from other origins trying to reach in.
const OAUTH_AWARE_HTML_PATHS = new Set(["/", "/index.html", "/oauth-complete.html", "/supralotto-admin.html"]);

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/auth/")) {
      return proxyToBackend(request, url);
    }

    // Static frontend assets — index.html, config.js, oauth-complete.html,
    // supralotto-admin.html, and anything else in frontend/.
    const assetResponse = await env.ASSETS.fetch(request);
    if (OAUTH_AWARE_HTML_PATHS.has(url.pathname)) {
      return withOAuthHeaders(assetResponse);
    }
    return assetResponse;
  },
};

function withOAuthHeaders(response) {
  // Response objects from env.ASSETS.fetch() are immutable — clone the
  // headers, mutate the clone, and construct a new Response wrapping the
  // same body stream, same as proxyToBackend() already does below.
  const headers = new Headers(response.headers);
  headers.set("Cross-Origin-Opener-Policy", "same-origin-allow-popups");
  headers.set("Cross-Origin-Resource-Policy", "same-site");
  // Deliberately NOT setting Cross-Origin-Embedder-Policy — that requires
  // every cross-origin resource this page loads (fonts, the Google OAuth
  // popup itself, etc.) to opt in via CORP/CORS, which this app doesn't
  // need and would silently break things that don't require it.
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

async function proxyToBackend(request, url) {
  const target = new URL(url.pathname + url.search, BACKEND);

  const headers = new Headers(request.headers);
  headers.set("Host", BACKEND_HOST);
  headers.set("X-Forwarded-Host", url.host);
  headers.set("X-Forwarded-Proto", "https");

  const init = {
    method: request.method,
    headers,
    body: ["GET", "HEAD"].includes(request.method) ? undefined : request.body,
    redirect: "manual",
  };

  let response;
  try {
    response = await fetch(target, init);
  } catch (err) {
    return new Response(
      JSON.stringify({ success: false, error: "Backend is unreachable right now. Please try again shortly." }),
      { status: 502, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } }
    );
  }

  // Upstream security and outage pages are HTML, but API callers expect JSON.
  if (url.pathname.startsWith("/api/") &&
      (response.headers.get("cf-mitigated") === "challenge" ||
       (response.status >= 500 && response.headers.get("Content-Type")?.includes("text/html")))) {
    return Response.json(
      { success: false, error: "The service is temporarily unavailable. Please try again shortly." },
      { status: 503, headers: { "Cache-Control": "no-store" } }
    );
  }

  const responseHeaders = new Headers(response.headers);
  responseHeaders.set("Cache-Control", "no-store");
  responseHeaders.delete("x-powered-by");

  // Rewrite Location if the backend ever redirects to its OWN (onrender.com)
  // host — that would otherwise briefly bounce the browser off the
  // frontend domain and back, which is exactly what breaks the same-origin
  // cookie guarantee this proxy exists for. Redirects to a different host
  // entirely (e.g. accounts.google.com for the Google consent screen) are
  // passed through unchanged — those are supposed to leave this origin.
  const location = responseHeaders.get("Location");
  if (location) {
    try {
      const loc = new URL(location, BACKEND);
      if (loc.host === BACKEND_HOST) {
        loc.protocol = url.protocol;
        loc.host = url.host;
        responseHeaders.set("Location", loc.toString());
      }
    } catch (e) {
      // Malformed Location header — leave it as-is rather than throwing.
    }
  }

  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers: responseHeaders,
  });
}
