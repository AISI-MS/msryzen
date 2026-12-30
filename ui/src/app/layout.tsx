import type { Metadata } from "next";
import { NuqsAdapter } from "nuqs/adapters/next/app";
import { ThemedToaster } from "@/msryzen/components/ThemedToaster";
import { THEME_BOOT_SCRIPT } from "@/msryzen/lib/theme-constants";
import "./globals.css";

// eslint-disable-next-line react-refresh/only-export-components -- Next.js App Router requires exporting metadata from layout.tsx
export const metadata: Metadata = {
  title: "MSRyzen",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html
      lang="zh-CN"
      suppressHydrationWarning
    >
      <head>
        {/* Static trusted constant from theme-constants.ts; applies saved theme pre-paint */}
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT_SCRIPT }} />
      </head>
      <body suppressHydrationWarning>
        <NuqsAdapter>{children}</NuqsAdapter>
        <ThemedToaster />
      </body>
    </html>
  );
}
