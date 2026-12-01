/**
 * DEPRECATED — not used.
 *
 * The Worker entry point moved to worker/index.js at the repo root, driven
 * by wrangler.jsonc at the repo root (assets.directory points at ./frontend,
 * so this frontend/ folder itself never needs its own Worker script).
 *
 * This file is kept only so a stale reference to it doesn't 404 confusingly;
 * it is excluded from the deployed asset bundle via frontend/.assetsignore
 * and is not referenced by any wrangler config. Safe to delete.
 */
