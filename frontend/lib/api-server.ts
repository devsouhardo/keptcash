import { auth } from "@clerk/nextjs/server";
import { apiFetch, type ApiTokenGetter } from "./api";

export async function serverApiFetch<T>(
  path: string,
  getToken?: ApiTokenGetter,
  init?: RequestInit,
): Promise<T> {
  const tokenGetter = getToken ?? (() => auth().then(({ getToken: clerkGetToken }) => clerkGetToken()));
  return apiFetch<T>(path, tokenGetter, init);
}
