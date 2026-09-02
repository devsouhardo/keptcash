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
};

export default nextConfig;
