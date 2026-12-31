"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Smartphone } from "lucide-react";
import { useState } from "react";
import { useApi } from "@/components/providers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useI18n } from "@/lib/i18n";
import { MIB, SOURCES, amount, undecidedPhone, type Sources } from "@/lib/sources";

const SUGGESTED_MB = "1024";

/** Asks once about a tethered phone, a phone's hotspot, or a paired phone that lends its data. */
export function PhoneConnectionBanner() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const row = undecidedPhone(useQuery({ queryKey: SOURCES, queryFn: api.sources }).data?.sources ?? []);
  const [megabytes, setMegabytes] = useState(SUGGESTED_MB);
  const decide = useMutation({
    mutationFn: (rule: Record<string, unknown>) => api.putSources({ rules: { [row?.key ?? ""]: rule } }),
    onSuccess: (data: Sources) => client.setQueryData(SOURCES, data),
  });
  if (!row) return null;
  const quota = amount(megabytes, MIB);

  return (
    <form
      role="status"
      id="phone-connection"
      className="flex flex-wrap items-center gap-3 border-b bg-accent px-4 py-2 text-sm"
      onSubmit={(event) => {
        event.preventDefault();
        if (quota > 0) decide.mutate({ enabled: true, quota });
      }}
    >
      <Smartphone className="size-4 shrink-0" />
      <span className="min-w-0 flex-1">
        {decide.error ? (
          decide.error.message
        ) : (
          <>
            <span className="font-medium">{t("tether.title")}</span> <bdi>{row.name}</bdi>
            <span className="block text-muted-foreground">{t("tether.body")}</span>
          </>
        )}
      </span>
      <label className="flex items-center gap-2">
        {t("tether.quota")}
        <Input
          dir="ltr"
          inputMode="decimal"
          className="h-8 w-24"
          value={megabytes}
          onChange={(event) => setMegabytes(event.target.value)}
        />
      </label>
      <Button type="submit" size="sm" variant="primary" disabled={decide.isPending || quota <= 0}>
        {t("tether.use")}
      </Button>
      <Button size="sm" variant="ghost" disabled={decide.isPending} onClick={() => decide.mutate({ enabled: false })}>
        {t("tether.not_now")}
      </Button>
    </form>
  );
}
