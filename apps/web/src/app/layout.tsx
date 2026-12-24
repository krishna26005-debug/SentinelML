import { GeistMono } from "geist/font/mono";
import { GeistSans } from "geist/font/sans";
import type { Metadata, Viewport } from "next";
import { Suspense } from "react";

import { Providers } from "@/components/providers";
import { Shell } from "@/components/shell";
import { THEME_BOOT } from "@/lib/theme";

import "./globals.css";

export const metadata: Metadata = {
  title: { default: "SentinelML", template: "%s · SentinelML" },
  description: "Incident replay, evidence and controlled recovery for ML classifiers.",
};

export const viewport: Viewport = { themeColor: "#0b0e13", colorScheme: "dark light" };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" data-theme="dark" className={`${GeistSans.variable} ${GeistMono.variable}`} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT }} />
      </head>
      <body>
        <Providers>
          <Suspense>
            <Shell>{children}</Shell>
          </Suspense>
        </Providers>
      </body>
    </html>
  );
}
