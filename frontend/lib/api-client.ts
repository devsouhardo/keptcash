"use client";

import { useAuth } from "@clerk/nextjs";
import { useMemo } from "react";
import { apiFetch, type ApiTokenGetter } from "./api";

export function useApi() {
  const { getToken } = useAuth();

  return useMemo(
    () => {
      const tokenGetter: ApiTokenGetter = () => getToken();
      return {
        fetch: <T,>(path: string, init?: RequestInit) =>
          apiFetch<T>(path, tokenGetter, init),
      };
    },
    [getToken],
  );
}
