/**
 * SupraLotto frontend configuration.
 *
 * This file tells the static frontend (index.html, supralotto-admin.html)
 * where the Flask REST API backend lives. It must sit in the SAME folder
 * as those HTML files — the Cloudflare Worker serves it as a plain static
 * asset alongside them.
 *
 * PRODUCTION (same-origin Cloudflare Worker proxy — see /worker/index.js
 * at the repo root): leave this as an empty string. The browser then
 * calls relative paths like /api/google/status and /auth/google/connect,
 * which land on THIS SAME origin (e.g.
 * https://supralotto-app.epaymenttracker.workers.dev) and are proxied
 * server-side to the Render backend by worker/index.js. This is required
 * for the Google session cookie to survive a full page reload — see
 * worker/index.js's header comment for why a cross-origin call breaks that.
 *
 * Do NOT point this at https://supralotto-api.onrender.com directly in
 * production; that bypasses the Worker proxy entirely (every /auth/* and
 * /api/* call would go straight to Render, cross-origin) and reintroduces
 * both the cross-site-cookie bug and, if the Worker itself isn't deployed,
 * exactly the kind of 404 that pointing this back at onrender.com was
 * masking. Browser JavaScript should never call the onrender.com URL.
 */
window.SUPRALOTTO_API_BASE = "";

/**
 * Local development ONLY (running `python app.py` on your machine with no
 * Worker in front of it): comment out the line above and uncomment this
 * one instead, pointing at your local Flask dev server.
 *
 *   window.SUPRALOTTO_API_BASE = "http://127.0.0.1:5000";
 *
 * See DEPLOYMENT.md for the full Cloudflare Worker + Render walkthrough.
 */
