"use client";

import { X } from "lucide-react";
import { Dialog } from "radix-ui";
import type { ReactNode } from "react";

import { cx } from "./ui";

/** Side sheet built on Radix Dialog: focus trap, Esc to close, focus restored to the trigger. */
export function Drawer({
  open,
  onOpenChange,
  title,
  subtitle,
  children,
  width = "min(560px, 100vw)",
  footer,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  title: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
  width?: string;
  footer?: ReactNode;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/40 data-[state=open]:animate-[fade-in_140ms_ease-out]" />
        <Dialog.Content
          style={{ width }}
          className={cx(
            "fixed top-0 right-0 z-50 flex h-dvh flex-col border-l border-line bg-panel shadow-[var(--shadow-pop)] outline-none",
            "data-[state=open]:animate-[fade-in_160ms_ease-out]",
          )}
        >
          <header className="flex items-start justify-between gap-3 border-b border-line px-5 py-3.5">
            <div className="min-w-0">
              <Dialog.Title className="truncate text-md font-semibold text-fg">{title}</Dialog.Title>
              {subtitle ? <Dialog.Description className="mt-0.5 text-xs text-fg-3">{subtitle}</Dialog.Description> : <Dialog.Description className="sr-only">Details</Dialog.Description>}
            </div>
            <Dialog.Close className="rounded-md p-1 text-fg-2 hover:bg-panel-2 hover:text-fg" aria-label="Close">
              <X className="size-4" aria-hidden />
            </Dialog.Close>
          </header>
          <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
          {footer && <footer className="border-t border-line px-5 py-3">{footer}</footer>}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
