"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { LogoMark } from "@/components/logo";
import { Button, ErrorState, Field, inputCls, Panel } from "@/components/ui";
import { api } from "@/lib/api";
import { useMe } from "@/lib/hooks";

export default function LoginPage() {
  const me = useMe();
  const qc = useQueryClient();
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => api("/v1/auth/login", { method: "POST", json: { email, password } }),
    onSuccess: async () => {
      await qc.invalidateQueries();
      router.push("/");
    },
  });
  return (
    <div className="mx-auto flex max-w-sm flex-col gap-4 px-4 py-16">
      <div className="flex items-center gap-2">
        <LogoMark size={28} />
        <h1 className="text-title font-semibold text-fg">Sign in</h1>
      </div>
      {me.data?.mode === "local" ? (
        <Panel>
          <p className="text-sm text-fg-2">This instance runs in local mode: it is bound to loopback and has no accounts. You are acting as <span className="num">{me.data.actor}</span>.</p>
        </Panel>
      ) : (
        <Panel>
          <form
            className="flex flex-col gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              login.mutate();
            }}
          >
            <Field label="Email" htmlFor="email"><input id="email" type="email" autoComplete="username" className={inputCls} value={email} onChange={(e) => setEmail(e.target.value)} required /></Field>
            <Field label="Password" htmlFor="pw"><input id="pw" type="password" autoComplete="current-password" className={inputCls} value={password} onChange={(e) => setPassword(e.target.value)} required /></Field>
            <Button type="submit" variant="primary" disabled={login.isPending}>{login.isPending ? "Signing in…" : "Sign in"}</Button>
            {login.isError && <ErrorState error={login.error} what="session" />}
          </form>
        </Panel>
      )}
    </div>
  );
}
