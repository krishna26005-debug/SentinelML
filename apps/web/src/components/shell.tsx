"use client";

import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  BarChart3,
  Boxes,
  ChevronsLeft,
  ChevronsRight,
  FlaskConical,
  Gauge,
  LifeBuoy,
  Menu,
  Moon,
  Search,
  Settings,
  Siren,
  Sun,
  Waves,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { api, type Incident, type Status } from "@/lib/api";
import { fmtTimeUTC } from "@/lib/format";
import { useCurrentProjectId, useMe, useProjects } from "@/lib/hooks";
import { useStored } from "@/lib/stored";
import { useTheme } from "@/lib/theme";

import { CommandMenu } from "./command-menu";
import { LogoMark } from "./logo";
import { Badge, cx, Kbd, Tip } from "./ui";

interface NavItem {
  label: string;
  href: (pid: number | null) => string | null;
  icon: ReactNode;
  match: (path: string) => boolean;
}

const GROUPS: { label: string; items: NavItem[] }[] = [
  {
    label: "Monitor",
    items: [
      { label: "Overview", href: (p) => (p ? `/projects/${p}` : null), icon: <Gauge className="size-4" aria-hidden />, match: (s) => /^\/projects\/\d+$/.test(s) },
    ],
  },
  {
    label: "Investigate",
    items: [
      { label: "Incidents", href: (p) => (p ? `/projects/${p}/incidents` : null), icon: <Siren className="size-4" aria-hidden />, match: (s) => /\/incidents/.test(s) },
      { label: "Drift explorer", href: (p) => (p ? `/projects/${p}/drift` : null), icon: <Waves className="size-4" aria-hidden />, match: (s) => s.endsWith("/drift") },
    ],
  },
  {
    label: "Experiment",
    items: [
      { label: "Simulation lab", href: () => "/lab", icon: <FlaskConical className="size-4" aria-hidden />, match: (s) => s.startsWith("/lab") },
      { label: "Benchmarks", href: () => "/benchmarks", icon: <BarChart3 className="size-4" aria-hidden />, match: (s) => s.startsWith("/benchmarks") },
    ],
  },
  {
    label: "Manage",
    items: [
      { label: "Models", href: (p) => (p ? `/projects/${p}/models` : null), icon: <Boxes className="size-4" aria-hidden />, match: (s) => s.endsWith("/models") },
      { label: "Recovery", href: (p) => (p ? `/projects/${p}/recovery` : null), icon: <LifeBuoy className="size-4" aria-hidden />, match: (s) => s.endsWith("/recovery") },
      { label: "Integrations & settings", href: () => "/settings", icon: <Settings className="size-4" aria-hidden />, match: (s) => s.startsWith("/settings") },
    ],
  },
];

function Rail({ collapsed, onToggle, mobileOpen, onNavigate }: { collapsed: boolean; onToggle: () => void; mobileOpen: boolean; onNavigate: () => void }) {
  const pathname = usePathname();
  const pid = useCurrentProjectId();
  return (
    <nav
      aria-label="Primary"
      className={cx(
        "flex h-dvh shrink-0 flex-col border-r border-line bg-panel transition-[width] duration-150",
        collapsed ? "w-14" : "w-[216px]",
        "max-lg:fixed max-lg:z-40 max-lg:w-[216px] max-lg:shadow-[var(--shadow-pop)]",
        mobileOpen ? "max-lg:translate-x-0" : "max-lg:-translate-x-full",
      )}
    >
      <div className="flex h-14 items-center gap-2 border-b border-line px-3.5">
        <Link href="/" className="flex items-center gap-2 rounded-md" onClick={onNavigate}>
          <LogoMark />
          {!collapsed && <span className="text-sm font-semibold tracking-tight text-fg">SentinelML</span>}
        </Link>
      </div>
      <div className="scroll-thin flex-1 overflow-y-auto px-2 py-3">
        {GROUPS.map((g) => (
          <div key={g.label} className="mb-4">
            {!collapsed && <div className="px-2 pb-1 text-2xs font-semibold tracking-wider text-fg-3 uppercase">{g.label}</div>}
            <ul className="flex flex-col gap-0.5">
              {g.items.map((it) => {
                const href = it.href(pid);
                const active = it.match(pathname);
                const body = (
                  <span
                    className={cx(
                      "relative flex h-8 items-center gap-2.5 rounded-md px-2 text-sm transition-colors duration-150",
                      active
                        ? "bg-accent-weak text-fg before:absolute before:top-1.5 before:bottom-1.5 before:-left-2 before:w-0.5 before:rounded-full before:bg-accent"
                        : "text-fg-2 hover:bg-panel-2 hover:text-fg",
                      !href && "opacity-45",
                    )}
                  >
                    <span className={cx(active && "text-accent")}>{it.icon}</span>
                    {!collapsed && <span className="truncate">{it.label}</span>}
                  </span>
                );
                return (
                  <li key={it.label}>
                    {href ? (
                      collapsed ? (
                        <Tip content={it.label}>
                          <Link href={href} aria-current={active ? "page" : undefined} aria-label={it.label} onClick={onNavigate}>
                            {body}
                          </Link>
                        </Tip>
                      ) : (
                        <Link href={href} aria-current={active ? "page" : undefined} onClick={onNavigate}>
                          {body}
                        </Link>
                      )
                    ) : (
                      <Tip content="Choose a project first (home page)">
                        <span aria-disabled="true">{body}</span>
                      </Tip>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
      <button
        onClick={onToggle}
        className="m-2 hidden h-8 items-center gap-2 rounded-md px-2 text-xs text-fg-3 hover:bg-panel-2 hover:text-fg lg:flex"
        aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
      >
        {collapsed ? <ChevronsRight className="size-4" aria-hidden /> : <ChevronsLeft className="size-4" aria-hidden />}
        {!collapsed && "Collapse"}
      </button>
    </nav>
  );
}

function ModeBadge() {
  const me = useMe();
  if (!me.data) return null;
  const m = me.data.mode;
  if (m === "showcase") return <Badge tone="warn" title="Public read-only showcase: mutations are disabled server-side">Read-only</Badge>;
  if (m === "local") return <Badge tone="accent" title="Local demo bound to loopback; you act as operator and approver">Demo · local</Badge>;
  return <Badge tone="neutral" title={`Signed in as ${me.data.actor}`}>Private · {me.data.actor}</Badge>;
}

function Freshness() {
  const pid = useCurrentProjectId();
  const projects = useProjects();
  const p = projects.data?.find((x) => x.id === pid);
  const status = useQuery({ queryKey: ["status"], queryFn: () => api<Status>("/v1/status"), refetchInterval: 10_000 });
  const me = useMe();
  // a read-only showcase runs no worker on purpose: nothing can be queued, so its absence is not a fault
  const down =
    status.data?.services.filter((s) => s.status !== "ok" && !(me.data?.mode === "showcase" && s.name === "worker")) ?? [];
  return (
    <div className="hidden items-center gap-2 text-xs text-fg-3 xl:flex">
      {status.isError ? (
        <Badge tone="fail">API disconnected</Badge>
      ) : down.length ? (
        <Tip content={down.map((s) => `${s.name}: ${s.detail}`).join("; ")}>
          <span>
            <Badge tone="warn">{down.map((s) => s.name).join(", ")} down</Badge>
          </span>
        </Tip>
      ) : status.data ? (
        <span className="flex items-center gap-1">
          <Activity className="size-3.5 text-ok" aria-hidden />
          services ok
        </span>
      ) : null}
      {p?.latest_as_of && (
        <span>
          data as of <span className="num text-fg-2">{fmtTimeUTC(p.latest_as_of)}</span>
          {p.clock === "replay" && <span> (event time)</span>}
        </span>
      )}
    </div>
  );
}

function Header({ onMenu, onCommand }: { onMenu: () => void; onCommand: () => void }) {
  const router = useRouter();
  const pid = useCurrentProjectId();
  const projects = useProjects();
  const [theme, setTheme] = useTheme();
  const current = projects.data?.find((p) => p.id === pid);
  return (
    <header className="flex h-14 shrink-0 items-center gap-3 border-b border-line bg-canvas px-4">
      <button className="rounded-md p-1.5 text-fg-2 hover:bg-panel-2 lg:hidden" onClick={onMenu} aria-label="Open navigation">
        <Menu className="size-4" aria-hidden />
      </button>
      <label className="sr-only" htmlFor="project-select">
        Project
      </label>
      <select
        id="project-select"
        className="h-8 max-w-[260px] min-w-[110px] shrink rounded-md border border-line bg-panel px-2 text-sm text-fg hover:border-line-strong"
        value={pid ?? ""}
        onChange={(e) => e.target.value && router.push(`/projects/${e.target.value}`)}
      >
        <option value="">{projects.data?.length ? "Select project…" : "No projects"}</option>
        {projects.data?.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
          </option>
        ))}
      </select>
      {current && (
        <span className="hidden sm:inline">
          <Badge tone="neutral" title="Recovery actions only change the internal sandbox serving slot">
            env: sandbox
          </Badge>
        </span>
      )}
      <div className="flex-1" />
      <Freshness />
      <button
        onClick={onCommand}
        className="flex h-8 items-center gap-2 rounded-md border border-line bg-panel px-2.5 text-xs text-fg-3 hover:border-line-strong hover:text-fg"
        aria-label="Open command menu"
      >
        <Search className="size-3.5" aria-hidden />
        <span className="hidden sm:inline">Search</span>
        <span className="hidden sm:inline">
          <Kbd>Ctrl K</Kbd>
        </span>
      </button>
      <ModeBadge />
      <button
        onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
        className="rounded-md p-1.5 text-fg-2 hover:bg-panel-2 hover:text-fg"
        aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
      >
        {theme === "dark" ? <Sun className="size-4" aria-hidden /> : <Moon className="size-4" aria-hidden />}
      </button>
    </header>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const [rail, setRail] = useStored("sentinel.rail");
  const collapsed = rail === "collapsed";
  const [mobileOpen, setMobileOpen] = useState(false);
  const [cmd, setCmd] = useState(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmd((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const toggle = () => setRail(collapsed ? "open" : "collapsed");
  return (
    <div className="flex h-dvh overflow-hidden">
      <a href="#main" className="sr-only-focusable fixed top-2 left-2 z-50 rounded-md bg-accent px-3 py-1.5 text-sm text-[#0b0e13]">
        Skip to content
      </a>
      <Rail collapsed={collapsed} onToggle={toggle} mobileOpen={mobileOpen} onNavigate={() => setMobileOpen(false)} />
      {mobileOpen && <div className="fixed inset-0 z-30 bg-black/40 lg:hidden" onClick={() => setMobileOpen(false)} aria-hidden />}
      <div className="flex min-w-0 flex-1 flex-col">
        <Header onMenu={() => setMobileOpen(true)} onCommand={() => setCmd(true)} />
        <main id="main" tabIndex={0} aria-label="Content" className="ambient scroll-thin min-w-0 flex-1 overflow-x-hidden overflow-y-auto">
          {children}
        </main>
      </div>
      <CommandMenu open={cmd} onOpenChange={setCmd} />
    </div>
  );
}

export function useIncidentsForCommand(pid: number | null) {
  return useQuery({
    queryKey: ["incidents", pid, "cmd"],
    queryFn: () => api<Incident[]>(`/v1/projects/${pid}/incidents`),
    enabled: !!pid,
    staleTime: 10_000,
  });
}

export function useNavTargets() {
  const pid = useCurrentProjectId();
  return useMemo(
    () =>
      GROUPS.flatMap((g) =>
        g.items.map((it) => ({ group: g.label, label: it.label, href: it.href(pid) })).filter((x): x is { group: string; label: string; href: string } => !!x.href),
      ),
    [pid],
  );
}
