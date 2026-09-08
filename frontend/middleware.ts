import { clerkMiddleware } from "@clerk/nextjs/server";

export default clerkMiddleware(async (auth, request) => {
  if (request.nextUrl.pathname.startsWith("/sign-in")) {
    return;
  }

  await auth.protect({
    unauthenticatedUrl: new URL("/sign-in", request.url).toString(),
  });
});

export const config = {
  // /api/* is the proxied FastAPI (OAuth callbacks, Clerk webhook): it does its
  // own bearer/signature checks and must not be redirected to sign-in.
  matcher: ["/((?!_next|api/|.*\\..*).*)"],
};
