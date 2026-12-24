"use client";

import { CornerDownLeft, Search } from "lucide-react";
import { useRouter } from "next/navigation";
import { Dialog } from "radix-ui";
import { useEffect, useMemo, useRef, useState } from "react";

import { useCurrentProjectId } from "@/lib/hooks";
import { useTheme } from "@/lib/theme";

import { useIncidentsForCommand, useNavTargets } from "./shell";
import { cx } from "./ui";

interface Cmd {
  id: string;
  group: string;
  label: string;
  hint?: string;
  run: () => void;
}

export function CommandMenu({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const router = useRouter();
  const pid = useCurrentProjectId();
  const nav = useNavTargets();
  const incidents = useIncidentsForCommand(open ? pid : null);
  const [theme, setTheme] = useTheme();
  const [q, setQ] = useState("");
  const [selState, setSelState] = useState({ key: "", i: 0 });
  const selKey = `${open}:${q}`;
  const sel = selState.key === selKey ? selState.i : 0;
  const setSel = (f: number | ((s: number) => number)) => setSelState({ key: selKey, i: typeof f === "function" ? f(sel) : f });
  const listRef = useRef<HTMLUListElement>(null);

  const cmds: Cmd[] = useMemo(() => {
    const go = (href: string) => () => {
      onOpenChange(false);
      router.push(href);
    };
    const out: Cmd[] = nav.map((n) => ({ id: `nav-${n.href}`, group: "Go to", label: n.label, hint: n.group, run: go(n.href) }));
    for (const i of incidents.data ?? []) {
      out.push({ id: `inc-${i.id}`, group: "Incidents", label: `#${i.ordinal} ${i.title}`, hint: i.severity, run: go(`/projects/${pid}/incidents/${i.id}`) });
    }
    out.push({ id: "lab", group: "Actions", label: "Try a replay (simulation lab)", run: go("/lab") });
    out.push({ id: "connect", group: "Actions", label: "Connect a model (SDK quickstart)", run: go("/settings#quickstart") });
    out.push({
      id: "theme",
      group: "Actions",
      label: `Switch to ${theme === "dark" ? "light" : "dark"} theme`,
      run: () => {
        setTheme(theme === "dark" ? "light" : "dark");
        onOpenChange(false);
      },
    });
    return out;
  }, [nav, incidents.data, pid, router, onOpenChange, theme, setTheme]);

  const filtered = useMemo(() => {
    const s = q.trim().toLowerCase();
    return s ? cmds.filter((c) => `${c.label} ${c.group} ${c.hint ?? ""}`.toLowerCase().includes(s)) : cmds;
  }, [cmds, q]);

  useEffect(() => {
    listRef.current?.querySelector(`[data-idx="${sel}"]`)?.scrollIntoView({ block: "nearest" });
  }, [sel]);

  return (
    <Dialog.Root open={open} onOpenChange={(o) => { onOpenChange(o); if (!o) setQ(""); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
        <Dialog.Content className="fixed top-[14vh] left-1/2 z-50 w-[min(560px,92vw)] -translate-x-1/2 overflow-hidden rounded-lg border border-line bg-panel shadow-[var(--shadow-pop)] outline-none">
          <Dialog.Title className="sr-only">Command menu</Dialog.Title>
          <Dialog.Description className="sr-only">Search destinations, incidents and actions. Use arrow keys and Enter.</Dialog.Description>
          <div className="flex items-center gap-2 border-b border-line px-3">
            <Search className="size-4 text-fg-3" aria-hidden />
            <input
              autoFocus
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Go to, incident, action…"
              aria-label="Search commands"
              aria-controls="cmd-list"
              aria-activedescendant={filtered[sel] ? `cmd-${filtered[sel].id}` : undefined}
              role="combobox"
              aria-expanded="true"
              className="h-11 flex-1 bg-transparent text-sm text-fg outline-none placeholder:text-fg-3"
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  setSel((s) => Math.min(s + 1, filtered.length - 1));
                } else if (e.key === "ArrowUp") {
                  e.preventDefault();
                  setSel((s) => Math.max(s - 1, 0));
                } else if (e.key === "Enter") {
                  e.preventDefault();
                  filtered[sel]?.run();
                }
              }}
            />
          </div>
          <ul id="cmd-list" role="listbox" ref={listRef} className="scroll-thin max-h-[50vh] overflow-y-auto p-1.5">
            {filtered.length === 0 && <li className="px-3 py-6 text-center text-sm text-fg-3">No matches</li>}
            {filtered.map((c, i) => (
              <li
                key={c.id}
                id={`cmd-${c.id}`}
                data-idx={i}
                role="option"
                aria-selected={i === sel}
                onMouseMove={() => setSel(i)}
                onClick={() => c.run()}
                className={cx("flex cursor-pointer items-center justify-between gap-3 rounded-md px-2.5 py-2 text-sm", i === sel ? "bg-accent-weak text-fg" : "text-fg-2")}
              >
                <span className="truncate">{c.label}</span>
                <span className="flex shrink-0 items-center gap-2 text-2xs text-fg-3">
                  {c.hint ?? c.group}
                  {i === sel && <CornerDownLeft className="size-3" aria-hidden />}
                </span>
              </li>
            ))}
          </ul>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
