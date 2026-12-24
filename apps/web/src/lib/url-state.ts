"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";

/** Filters live in the URL (shareable, no secrets). */
export function useUrlState() {
  const sp = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const get = useCallback((k: string) => sp.get(k), [sp]);
  const set = useCallback(
    (patch: Record<string, string | null | undefined>, mode: "push" | "replace" = "replace") => {
      const u = new URLSearchParams(sp.toString());
      for (const [k, v] of Object.entries(patch)) {
        if (v === null || v === undefined || v === "") u.delete(k);
        else u.set(k, v);
      }
      const q = u.toString();
      const href = q ? `${pathname}?${q}` : pathname;
      if (mode === "push") router.push(href, { scroll: false });
      else router.replace(href, { scroll: false });
    },
    [sp, router, pathname],
  );
  return { get, set, params: sp };
}
