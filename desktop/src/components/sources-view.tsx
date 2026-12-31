"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { GuestsSection } from "@/components/guests";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Switch } from "@/components/ui/switch";
import { bytes, speed } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import {
  MIB,
  MODES,
  SOURCES,
  amount,
  kindKey,
  quotaPercent,
  reasonKey,
  shownAmount,
  stateKey,
  type SourceRow,
  type Sources,
} from "@/lib/sources";

const PERIODS = ["day", "month", "none"] as const;

function useSave() {
  const api = useApi();
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.putSources,
    onSuccess: (data: Sources) => client.setQueryData(SOURCES, data),
  });
}

/** A number that is typed, then saved on leaving the field or with Enter. */
function Amount({
  id,
  label,
  value,
  unit,
  onSave,
}: {
  id: string;
  label: string;
  value: number;
  unit: number;
  onSave: (value: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    if (draft !== null && amount(draft, unit) !== value) onSave(amount(draft, unit));
    setDraft(null);
  };
  return (
    <Field label={label} htmlFor={id}>
      <Input
        id={id}
        dir="ltr"
        inputMode="decimal"
        value={draft ?? shownAmount(value, unit)}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => event.key === "Enter" && commit()}
      />
    </Field>
  );
}

function Badge({ children }: { children: string }) {
  return <span className="rounded-full bg-muted px-2 py-0.5 text-xs">{children}</span>;
}

function Source({ row }: { row: SourceRow }) {
  const i18n = useI18n();
  const { t } = i18n;
  const api = useApi();
  const client = useQueryClient();
  const save = useSave();
  const reset = useMutation({
    mutationFn: () => api.resetSource(row.key),
    onSettled: () => client.invalidateQueries({ queryKey: SOURCES }),
  });
  const rule = (changes: Record<string, unknown>) => save.mutate({ rules: { [row.key]: changes } });
  const filled = quotaPercent(row);
  const id = `source-${row.name}`;

  return (
    <li className="grid gap-3 rounded-lg border bg-card p-5" data-source={row.name}>
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">
          <bdi>{row.name}</bdi>
        </h2>
        <Badge>{t(kindKey(row.kind))}</Badge>
        {row.primary ? <Badge>{t("sources.primary")}</Badge> : null}
        {row.metered ? <Badge>{t("sources.metered")}</Badge> : null}
        <span className="text-sm text-muted-foreground">{t(stateKey(row.state))}</span>
        <label className="ms-auto flex items-center gap-2 text-sm">
          {t("sources.use")}
          <Switch checked={row.enabled} onCheckedChange={(enabled) => rule({ enabled })} />
        </label>
      </div>
      {row.shares_line_with ? (
        <p className="text-sm text-muted-foreground">
          {t("sources.shares", { name: row.shares_line_with })}
        </p>
      ) : null}
      {row.phone ? (
        <p className="flex flex-wrap gap-x-5 gap-y-1 text-sm tabular-nums" data-phone-state>
          {row.phone.battery === null ? null : (
            <span>
              {t("sources.phone.battery")}: {t("sources.phone.percent", { n: row.phone.battery })}
              {row.phone.charging ? ` (${t("sources.phone.charging")})` : ""}
            </span>
          )}
          <span>
            {t("sources.phone.temperature")}:{" "}
            {t(row.phone.hot ? "sources.phone.hot" : "sources.phone.normal")}
          </span>
          {row.phone.network ? (
            <span>
              {t("sources.phone.signal")}: <bdi dir="ltr">{row.phone.network}</bdi>
            </span>
          ) : null}
          {row.phone.left === null ? null : (
            <span>
              {t("sources.phone.left")}: {bytes(i18n, row.phone.left)}
            </span>
          )}
        </p>
      ) : null}
      <p className="flex flex-wrap gap-x-5 gap-y-1 text-sm tabular-nums">
        <span>
          {t("sources.speed")}: {speed(i18n, row.speed) || "—"}
        </span>
        <span>
          {t("sources.latency")}:{" "}
          {row.latency_ms ? t("sources.milliseconds", { n: row.latency_ms }) : "—"}
        </span>
        <span>
          {t("sources.session")}: {bytes(i18n, row.bytes)}
        </span>
        <span>
          {t("sources.used")}: {bytes(i18n, row.used)}
          {row.rule.quota ? ` / ${bytes(i18n, row.rule.quota)}` : ""}
        </span>
      </p>
      {filled === null ? null : (
        <Progress label={t("sources.quota.used")} value={filled} tone={filled >= 100 ? "danger" : "primary"} />
      )}
      <details className="text-sm">
        <summary className="cursor-pointer font-medium">{t("sources.rules")}</summary>
        <div className="mt-3 grid items-end gap-3 sm:grid-cols-3">
          <Field label={t("sources.metered")} htmlFor={`${id}-metered`}>
            <Select
              id={`${id}-metered`}
              value={String(row.rule.metered ?? "")}
              onChange={(event) =>
                rule({ metered: event.target.value === "" ? null : event.target.value === "true" })
              }
            >
              <option value="">{t("sources.metered.detect")}</option>
              <option value="true">{t("sources.yes")}</option>
              <option value="false">{t("sources.no")}</option>
            </Select>
          </Field>
          <Amount
            id={`${id}-quota`}
            label={t("sources.quota")}
            value={row.rule.quota ?? 0}
            unit={MIB}
            onSave={(quota) => rule({ quota })}
          />
          <Field label={t("sources.period")} htmlFor={`${id}-period`}>
            <Select
              id={`${id}-period`}
              value={row.rule.period ?? "month"}
              onChange={(event) => rule({ period: event.target.value })}
            >
              {PERIODS.map((period) => (
                <option key={period} value={period}>
                  {t(`sources.period.${period}`)}
                </option>
              ))}
            </Select>
          </Field>
          <Amount
            id={`${id}-cap`}
            label={t("sources.cap")}
            value={row.rule.cap ?? 0}
            unit={1024}
            onSave={(cap) => rule({ cap })}
          />
          <Field label={t("sources.priority")} htmlFor={`${id}-priority`}>
            <Select
              id={`${id}-priority`}
              value={row.rule.priority ?? 5}
              onChange={(event) => rule({ priority: Number(event.target.value) })}
            >
              {Array.from({ length: 10 }, (_, priority) => (
                <option key={priority} value={priority}>
                  {priority}
                </option>
              ))}
            </Select>
          </Field>
          <Amount
            id={`${id}-share`}
            label={t("sources.share")}
            value={row.rule.max_share ?? 0.5}
            unit={0.01}
            onSave={(share) => rule({ max_share: share > 0 ? Math.min(1, share) : 0.5 })}
          />
        </div>
        <p className="mt-2 text-xs text-muted-foreground">{t("sources.rules.hint")}</p>
        <Button size="sm" className="mt-2" disabled={reset.isPending} onClick={() => reset.mutate()}>
          {t("sources.reset")}
        </Button>
      </details>
      {save.error ? (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      ) : null}
    </li>
  );
}

function EchoUrl({ value }: { value: string }) {
  const { t } = useI18n();
  const save = useSave();
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <form
      className="grid gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate({ echo_url: (draft ?? value).trim() }, { onSuccess: () => setDraft(null) });
      }}
    >
      <Field label={t("sources.echo")} htmlFor="sources-echo" hint={t("sources.echo.hint")}>
        <Input
          id="sources-echo"
          dir="ltr"
          placeholder="https://…"
          value={draft ?? value}
          onChange={(event) => setDraft(event.target.value)}
        />
      </Field>
      <div>
        <Button type="submit" size="sm" disabled={draft === null || save.isPending}>
          {t("action.save")}
        </Button>
      </div>
      {save.error ? (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      ) : null}
    </form>
  );
}

export function SourcesView() {
  const i18n = useI18n();
  const { t } = i18n;
  const api = useApi();
  const state = useQuery({ queryKey: SOURCES, queryFn: api.sources });
  const save = useSave();
  const data = state.data;
  const reason = data ? reasonKey(data.reason) : null;

  return (
    <div className="flex h-screen flex-col">
      <header className="flex items-center gap-2 border-b bg-card px-4 py-2.5">
        <Button asChild size="icon" variant="ghost" aria-label={t("nav.downloads")}>
          <Link href="/">
            <ArrowLeft className="rtl:rotate-180" />
          </Link>
        </Button>
        <h1 className="font-semibold">{t("sources.title")}</h1>
      </header>
      <main className="flex-1 overflow-y-auto">
        {data ? (
          <div className="mx-auto grid max-w-3xl gap-5 p-6">
            <Section title={t("sources.combined")} body={t("sources.body")}>
              <Field label={t("sources.mode")} htmlFor="sources-mode">
                <Select
                  id="sources-mode"
                  value={data.mode}
                  onChange={(event) => save.mutate({ mode: event.target.value })}
                >
                  {MODES.map((mode) => (
                    <option key={mode} value={mode}>
                      {t(`sources.mode.${mode}`)}
                    </option>
                  ))}
                </Select>
              </Field>
              <p role="status" className="text-sm">
                {data.active ? t("sources.active") : reason ? t(reason) : null}
                {data.speed > 0 ? ` · ${speed(i18n, data.speed)}` : ""}
              </p>
              <EchoUrl value={data.echo_url} />
            </Section>
            <Section title={t("mirrors.title")} body={t("mirrors.body")}>
              <label className="flex items-center justify-between gap-4 text-sm">
                {t("mirrors.use")}
                <Switch
                  id="sources-mirrors"
                  checked={data.mirrors}
                  onCheckedChange={(mirrors) => save.mutate({ mirrors })}
                />
              </label>
            </Section>
            {data.sources.length ? (
              <ul className="grid gap-4">
                {data.sources.filter((row) => row.kind !== "guest").map((row) => (
                  <Source key={row.key} row={row} />
                ))}
              </ul>
            ) : (
              <p className="text-sm text-muted-foreground">{t("sources.empty")}</p>
            )}
            <GuestsSection />
          </div>
        ) : state.error ? (
          <p className="p-6 text-sm text-danger">{state.error.message}</p>
        ) : null}
      </main>
    </div>
  );
}
