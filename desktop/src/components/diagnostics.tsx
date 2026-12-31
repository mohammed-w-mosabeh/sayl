"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleX, TriangleAlert } from "lucide-react";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { checkLabel, needsRepair, sortChecks, type Check } from "@/lib/diagnostics";
import { useI18n } from "@/lib/i18n";

const KEY = ["diagnostics"];
const ICONS = {
  ok: <CircleCheck className="size-4 shrink-0 text-success" aria-hidden />,
  warn: <TriangleAlert className="size-4 shrink-0 text-warning" aria-hidden />,
  fail: <CircleX className="size-4 shrink-0 text-danger" aria-hidden />,
};

function CheckRow({ check }: { check: Check }) {
  const { t } = useI18n();
  const label = checkLabel(check.name);
  return (
    <li className="flex items-start gap-3 py-2 text-sm">
      <span className="mt-0.5">{ICONS[check.status]}</span>
      <div className="grid min-w-0 gap-0.5">
        <p className="font-medium">
          {label ? <span>{t(label)}</span> : <bdi dir="ltr">{check.name}</bdi>}
          <span className="sr-only"> {t(`diag.status.${check.status}`)}</span>
        </p>
        <p className="break-words text-muted-foreground">
          <bdi dir="ltr">{check.detail}</bdi>
        </p>
        {check.status !== "ok" && check.fix && !check.repair ? (
          <code dir="ltr" className="w-fit max-w-full rounded bg-muted px-1.5 py-0.5 text-xs break-all">
            {check.fix}
          </code>
        ) : null}
      </div>
    </li>
  );
}

/** The checks behind `sayl doctor`, and one button that undoes what Sayl left behind. */
export function Diagnostics() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const checks = useQuery({ queryKey: KEY, queryFn: api.diagnostics, staleTime: 30_000 });
  const repair = useMutation({
    mutationFn: api.repairDiagnostics,
    onSuccess: (result) => client.setQueryData(KEY, result.checks),
  });
  const rows = sortChecks(checks.data ?? []);
  const failed = repair.data?.repaired.filter((item) => !item.ok) ?? [];
  const busy = checks.isFetching || repair.isPending;

  return (
    <Section title={t("diag.title")} body={t("diag.body")}>
      <ul className="divide-y" aria-busy={busy}>
        {rows.map((check) => (
          <CheckRow key={check.name} check={check} />
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-3">
        <Button id="diag-repair" size="sm" disabled={busy || !needsRepair(rows)} onClick={() => repair.mutate()}>
          {t("diag.repair")}
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => void checks.refetch()}>
          {t("diag.again")}
        </Button>
        <p role="status" className="text-sm text-muted-foreground">
          {repair.isSuccess && !failed.length ? t("diag.repaired") : null}
        </p>
      </div>
      {failed.map((item) => (
        <p key={item.repair} role="alert" className="text-sm text-danger" dir="ltr">
          {item.detail}
        </p>
      ))}
      {checks.error || repair.error ? (
        <p role="alert" className="text-sm text-danger">
          {(repair.error ?? checks.error)?.message}
        </p>
      ) : null}
    </Section>
  );
}
