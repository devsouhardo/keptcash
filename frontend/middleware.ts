import { clerkMiddleware } from "@clerk/nextjs/server";

export default clerkMiddleware(async (auth, request) => {
  if (request.nextUrl.pathname.startsWith("/sign-in")) {
    return;
  }

  // Clerk carries this parameter through sign-in and factor-two; without it,
  // the component falls back to "/" once the MFA challenge completes.
  const signInUrl = new URL("/sign-in", request.url);
  signInUrl.searchParams.set("redirect_url", request.nextUrl.href);

  await auth.protect({
    unauthenticatedUrl: signInUrl.toString(),
  });
});

export const config = {
  // /api/* is the proxied FastAPI (OAuth callbacks, Clerk webhook): it does its
  // own bearer/signature checks and must not be redirected to sign-in.
  matcher: ["/((?!_next|api/|.*\\..*).*)"],
};
