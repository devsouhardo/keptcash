import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // `next build` and `next dev` share `.next` by default, so running the
  // production build while the dev server is up rewrites that tree underneath
  // it — the dev server keeps running but serves MODULE_NOT_FOUND until it is
  // restarted, failing e2e specs unrelated to whatever changed.
  //
  // scripts/checks.sh sets NEXT_DIST_DIR so its build lands elsewhere and the
  // dev server is left alone. CI sets nothing, so `build` and `start` there
  // keep sharing the default `.next`.
  distDir: process.env.NEXT_DIST_DIR ?? ".next",
  // frontend/Dockerfile sets NEXT_STANDALONE=1 for the self-contained server;
  // dev and CI keep `next start`, which does not run on a standalone tree.
  output: process.env.NEXT_STANDALONE ? "standalone" : undefined,
  // Same-origin API: the browser calls /api/* on this host and Next proxies it
  // to FastAPI, so one public domain serves both and no CORS is needed. The
  // destination is fixed at build time (API_URL; the Docker image bakes the
  // compose service name).
  async rewrites() {
    const api = process.env.API_URL ?? "http://localhost:8000";
    return [{ source: "/api/:path*", destination: `${api}/:path*` }];
  },
};

export default nextConfig;
