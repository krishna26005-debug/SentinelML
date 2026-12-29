"use client";

import clsx from "clsx";
import {
  AlertTriangle,
  CircleSlash,
  Clock,
  Loader2,
  Lock,
  RefreshCw,
  ShieldAlert,
  WifiOff,
  XCircle,
} from "lucide-react";
import { Tooltip as RTooltip } from "radix-ui";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { forwardRef } from "react";

import { ApiError } from "@/lib/api";

export function cx(...a: Parameters<typeof clsx>) {
  return clsx(...a);
}

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md";
  icon?: ReactNode;
};

export const Button = forwardRef<HTMLButtonElement, BtnProps>(function Button(
  { variant = "secondary", size = "md", icon, className, children, ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      className={cx(
        "inline-flex items-center justify-center gap-1.5 rounded-md border font-medium whitespace-nowrap transition-[color,background-color,border-color,filter] duration-150 disabled:cursor-not-allowed disabled:opacity-45",
        size === "sm" ? "h-7 px-2.5 text-xs" : "h-8 px-3 text-sm",
        variant === "primary" && "border-transparent bg-accent text-[#0b0e13] shadow-[0_4px_14px_-4px_var(--accent)] hover:brightness-110",
        variant === "secondary" && "border-line bg-panel-2 text-fg hover:border-line-strong",
        variant === "ghost" && "border-transparent bg-transparent text-fg-2 hover:bg-panel-2 hover:text-fg",
        variant === "danger" && "border-fail/40 bg-fail-weak text-fail hover:border-fail",
        className,
      )}
      {...rest}
    >
      {icon}
      {children}
    </button>
  );
});

export function Panel({
  title,
  actions,
  children,
  className,
  bodyClassName,
  id,
  subtitle,
  scrollable,
}: {
  /** Body scrolls on its own: make it keyboard-reachable (WCAG 2.1.1). */
  scrollable?: boolean;
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  id?: string;
}) {
  return (
    <section id={id} className={cx("surface min-w-0 rounded-lg border border-line", className)} aria-label={typeof title === "string" ? title : undefined}>
      {(title || actions) && (
        <header className="flex min-h-11 items-center justify-between gap-3 border-b border-line px-4 py-2">
          <div className="min-w-0">
            {title && <h2 className="truncate text-sm font-semibold text-fg">{title}</h2>}
            {subtitle && <p className="truncate text-xs text-fg-3">{subtitle}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-1.5">{actions}</div>}
        </header>
      )}
      <div
        className={cx("p-4", bodyClassName)}
        {...(scrollable ? { tabIndex: 0, role: "region", "aria-label": typeof title === "string" ? `${title} (scrollable)` : "Scrollable content" } : {})}
      >
        {children}
      </div>
    </section>
  );
}

const SEV: Record<string, string> = {
  critical: "bg-fail-weak text-fail border-fail/40",
  high: "bg-fail-weak text-fail border-fail/30",
  medium: "bg-warn-weak text-warn border-warn/30",
  low: "bg-panel-2 text-fg-2 border-line",
};
const SEV_SYMBOL: Record<string, string> = { critical: "▲▲", high: "▲", medium: "◆", low: "○" };

export function SeverityBadge({ severity }: { severity: string }) {
  return (
    <span className={cx("inline-flex items-center gap-1 rounded-sm border px-1.5 py-px text-2xs font-semibold uppercase tracking-wide", SEV[severity] ?? SEV.low)}>
      <span aria-hidden>{SEV_SYMBOL[severity] ?? "○"}</span>
      {severity}
    </span>
  );
}

export function Badge({ children, tone = "neutral", className, title }: { children: ReactNode; tone?: "neutral" | "accent" | "ok" | "warn" | "fail" | "control"; className?: string; title?: string }) {
  return (
    <span
      title={title}
      className={cx(
        "inline-flex items-center gap-1 rounded-sm border px-1.5 py-px text-2xs font-medium whitespace-nowrap",
        tone === "neutral" && "border-line bg-panel-2 text-fg-2",
        tone === "accent" && "border-accent/40 bg-accent-weak text-accent",
        tone === "ok" && "border-ok/30 bg-ok-weak text-ok",
        tone === "warn" && "border-warn/30 bg-warn-weak text-warn",
        tone === "fail" && "border-fail/30 bg-fail-weak text-fail",
        tone === "control" && "border-control/30 text-control",
        className,
      )}
    >
      {children}
    </span>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="rounded-sm border border-line bg-panel-2 px-1 font-mono text-2xs text-fg-2">{children}</kbd>;
}

export function Tip({ content, children }: { content: ReactNode; children: ReactNode }) {
  return (
    <RTooltip.Root delayDuration={250}>
      <RTooltip.Trigger asChild>{children}</RTooltip.Trigger>
      <RTooltip.Portal>
        <RTooltip.Content
          sideOffset={6}
          collisionPadding={8}
          className="z-50 max-w-xs rounded-md border border-line bg-panel-2 px-2.5 py-1.5 text-xs text-fg shadow-[var(--shadow-pop)]"
        >
          {content}
        </RTooltip.Content>
      </RTooltip.Portal>
    </RTooltip.Root>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cx("animate-pulse rounded-md bg-panel-2", className)} aria-hidden />;
}

type StateKind = "loading" | "empty" | "error" | "disconnected" | "forbidden" | "insufficient" | "stale" | "cancelled" | "failed";

const STATE_ICON: Record<StateKind, ReactNode> = {
  loading: <Loader2 className="size-4 animate-spin" aria-hidden />,
  empty: <CircleSlash className="size-4" aria-hidden />,
  error: <XCircle className="size-4 text-fail" aria-hidden />,
  disconnected: <WifiOff className="size-4 text-warn" aria-hidden />,
  forbidden: <Lock className="size-4 text-warn" aria-hidden />,
  insufficient: <AlertTriangle className="size-4 text-warn" aria-hidden />,
  stale: <Clock className="size-4 text-warn" aria-hidden />,
  cancelled: <CircleSlash className="size-4" aria-hidden />,
  failed: <ShieldAlert className="size-4 text-fail" aria-hidden />,
};

export function StateView({
  kind,
  title,
  detail,
  action,
  onRetry,
  compact,
}: {
  kind: StateKind;
  title: string;
  detail?: ReactNode;
  action?: ReactNode;
  onRetry?: () => void;
  compact?: boolean;
}) {
  return (
    <div role={kind === "error" || kind === "failed" ? "alert" : "status"} className={cx("flex flex-col items-start gap-2 text-sm", compact ? "py-2" : "py-8")}>
      <div className="flex items-center gap-2 font-medium text-fg">
        {STATE_ICON[kind]}
        {title}
      </div>
      {detail && <div className="max-w-prose text-fg-2">{detail}</div>}
      <div className="flex gap-2">
        {onRetry && (
          <Button size="sm" onClick={onRetry} icon={<RefreshCw className="size-3.5" aria-hidden />}>
            Retry
          </Button>
        )}
        {action}
      </div>
    </div>
  );
}

/** Map a query error to the right distinct state. */
export function ErrorState({ error, onRetry, what = "data" }: { error: unknown; onRetry?: () => void; what?: string }) {
  if (error instanceof ApiError) {
    if (error.code === "disconnected" || error.status === 0 || error.status === 502 || error.status === 504)
      return <StateView kind="disconnected" title="API unreachable" detail="The SentinelML API did not respond. Check that the api service is running." onRetry={onRetry} />;
    if (error.status === 401) return <StateView kind="forbidden" title="Sign in required" detail="This workspace requires authentication." action={<a className="text-accent underline" href="/login">Sign in</a>} />;
    if (error.status === 403) return <StateView kind="forbidden" title="Not permitted" detail={error.message} />;
    if (error.status === 404) return <StateView kind="empty" title="Not found" detail={`This ${what} does not exist or is not in your workspace.`} />;
    return <StateView kind="error" title={`Could not load ${what}`} detail={<span>{error.message} <span className="num text-fg-3">({error.code}{error.requestId ? ` · ${error.requestId}` : ""})</span></span>} onRetry={onRetry} />;
  }
  return <StateView kind="error" title={`Could not load ${what}`} detail={String(error)} onRetry={onRetry} />;
}

export function Field({ label, children, hint, htmlFor }: { label: string; children: ReactNode; hint?: ReactNode; htmlFor?: string }) {
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={htmlFor} className="text-xs font-medium text-fg-2">
        {label}
      </label>
      {children}
      {hint && <p className="text-2xs text-fg-3">{hint}</p>}
    </div>
  );
}

export const inputCls =
  "h-8 rounded-md border border-line bg-inset px-2.5 text-sm text-fg placeholder:text-fg-3 hover:border-line-strong focus-visible:border-accent";

export function KeyValue({ items, className }: { items: [ReactNode, ReactNode][]; className?: string }) {
  return (
    <dl className={cx("grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm", className)}>
      {items.map(([k, v], i) => (
        <div key={i} className="contents">
          <dt className="text-fg-3">{k}</dt>
          <dd className="min-w-0 truncate text-fg">{v}</dd>
        </div>
      ))}
    </dl>
  );
}
