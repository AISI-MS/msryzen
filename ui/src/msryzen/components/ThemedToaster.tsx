"use client";

import React from "react";
import { Toaster } from "sonner";
import { useTheme } from "@/msryzen/lib/theme";

export function ThemedToaster() {
  const { resolvedTheme } = useTheme();
  return (
    <Toaster
      theme={resolvedTheme}
      closeButton
      richColors
    />
  );
}
