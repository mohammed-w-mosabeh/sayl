"use client";

import { Providers } from "@/components/providers";
import { SourcesView } from "@/components/sources-view";

export default function Page() {
  return (
    <Providers>
      <SourcesView />
    </Providers>
  );
}
