"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Pencil, Plus, Trash2, Upload, Zap, ZapOff } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { useI18n } from "@/lib/i18n";
import {
  clock,
  cutBlocks,
  dayAfter,
  dayName,
  holdText,
  POWER,
  rulesText,
  WEEK,
  windowBlocks,
  type Block,
  type Cut,
  type Day,
  type Power,
  type Rules,
  type Timetable,
  type Window,
} from "@/lib/power";
import { SOURCES } from "@/lib/sources";
import { cn } from "@/lib/utils";

const KIB = 1024;

function usePower() {
  const api = useApi();
  const client = useQueryClient();
  const power = useQuery({ queryKey: POWER, queryFn: api.power, refetchInterval: 60_000 });
  return { power: power.data, settle: (data: Power) => client.setQueryData(POWER, data) };
}

/** Above the list while downloads wait, with a way to go on at once. */
export function PowerBanner() {
  const i18n = useI18n();
  const { t } = i18n;
  const api = useApi();
  const { power, settle } = usePower();
  const anyway = useMutation({ mutationFn: () => api.downloadAnyway(true), onSuccess: settle });
  const text = holdText(i18n, power?.state);
  if (!text) return null;
  return (
    <div id="power-banner" role="status" className="flex items-center gap-3 border-b bg-warning/15 px-4 py-2 text-sm">
      <ZapOff className="size-4 shrink-0 text-warning" />
      <span className="flex-1">{text}</span>
      <Button asChild size="sm" variant="ghost">
        <Link href="/power/">{t("nav.power")}</Link>
      </Button>
      <Button size="sm" onClick={() => anyway.mutate()} disabled={anyway.isPending}>
        {t("power.anyway")}
      </Button>
    </div>
  );
}

// The week

function Blocks({ blocks, className }: { blocks: Block[]; className: string }) {
  return blocks.map((block) => (
    <span
      key={block.key}
      title={block.label}
      className={cn("absolute rounded-sm", className)}
      style={{ insetInlineStart: `${block.start}%`, width: `${block.size}%` }}
    />
  ));
}

function Timeline({ power }: { power: Power }) {
  const i18n = useI18n();
  const { t } = i18n;
  const now = new Date();
  const first = dayAfter(now, 0);
  const passed = ((now.getHours() * 60 + now.getMinutes()) / 1440) * 100;
  return (
    <div id="power-timeline" className="grid gap-1.5">
      <div className="ms-24 flex justify-between text-xs text-muted-foreground" aria-hidden>
        {["00", "06", "12", "18", "24"].map((hour) => (
          <span key={hour}>{hour}</span>
        ))}
      </div>
      <ul className="grid gap-1.5">
        {Array.from({ length: 7 }, (_, index) => {
          const day = dayAfter(first, index);
          const name = index === 0 ? t("power.today") : dayName(i18n, WEEK[day.getDay()] as Day, "long");
          const windows = windowBlocks(power.timetable.windows ?? [], day);
          const cuts = cutBlocks(power.upcoming, day);
          return (
            <li key={day.getTime()} className="flex items-center gap-2 text-xs">
              <span className="w-22 shrink-0 truncate">{name}</span>
              <span className="sr-only">
                {t("power.timeline.day", { windows: windows.length, cuts: cuts.length })}
              </span>
              <div aria-hidden className="relative h-6 flex-1 overflow-hidden rounded-md bg-muted">
                <Blocks blocks={windows} className="inset-y-0 bg-primary/35" />
                <Blocks blocks={cuts} className="inset-y-1 bg-danger/75" />
                {index === 0 ? (
                  <span className="absolute inset-y-0 w-0.5 bg-foreground" style={{ insetInlineStart: `${passed}%` }} />
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>
      <p className="flex gap-4 text-xs text-muted-foreground">
        <span className="flex items-center gap-1.5">
          <span className="size-3 rounded-sm bg-primary/35" /> {t("power.windows")}
        </span>
        <span className="flex items-center gap-1.5">
          <span className="size-3 rounded-sm bg-danger/75" /> {t("power.cuts")}
        </span>
      </p>
    </div>
  );
}

// Forms

function DayPicker({ value, onChange }: { value: Day[]; onChange: (days: Day[]) => void }) {
  const i18n = useI18n();
  return (
    <div role="group" aria-label={i18n.t("power.days")} className="flex flex-wrap gap-1">
      {WEEK.map((day) => {
        const on = value.includes(day);
        return (
          <button
            key={day}
            type="button"
            aria-pressed={on}
            aria-label={dayName(i18n, day, "long")}
            onClick={() => onChange(on ? value.filter((item) => item !== day) : [...value, day])}
            className={cn(
              "h-8 rounded-md border px-2.5 text-xs",
              on ? "border-primary bg-primary text-primary-foreground" : "bg-card hover:bg-muted",
            )}
          >
            {dayName(i18n, day)}
          </button>
        );
      })}
    </div>
  );
}

function Times({
  id,
  start,
  end,
  onChange,
}: {
  id: string;
  start: string;
  end: string;
  onChange: (values: { start?: string; end?: string }) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="grid grid-cols-2 gap-3">
      <Field label={t("power.from")} htmlFor={`${id}-start`}>
        <Input id={`${id}-start`} type="time" dir="ltr" required value={start} onChange={(e) => onChange({ start: e.target.value })} />
      </Field>
      <Field label={t("power.to")} htmlFor={`${id}-end`}>
        <Input id={`${id}-end`} type="time" dir="ltr" required value={end} onChange={(e) => onChange({ end: e.target.value })} />
      </Field>
    </div>
  );
}

interface Connection {
  key: string;
  name: string;
}

/** Whether downloads run, how fast, and over what. */
function RulesFields({
  id,
  rules,
  connections,
  onChange,
}: {
  id: string;
  rules: Rules;
  connections: Connection[];
  onChange: (rules: Rules) => void;
}) {
  const { t } = useI18n();
  const limit = rules.speed_limit ?? null;
  const sources = rules.sources ?? "all";
  const speed = limit === null ? "usual" : limit === 0 ? "full" : "at";
  const chosen = Array.isArray(sources) ? sources : null;
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <Field label={t("power.downloads")} htmlFor={`${id}-downloads`}>
        <Select
          id={`${id}-downloads`}
          value={rules.downloads === false ? "pause" : "run"}
          onChange={(e) => onChange({ ...rules, downloads: e.target.value === "run" })}
        >
          <option value="run">{t("power.downloads.run")}</option>
          <option value="pause">{t("power.downloads.pause")}</option>
        </Select>
      </Field>
      {rules.downloads === false ? null : (
        <>
          <Field label={t("power.speed")} htmlFor={`${id}-speed`}>
            <div className="flex gap-2">
              <Select
                id={`${id}-speed`}
                value={speed}
                onChange={(e) =>
                  onChange({ ...rules, speed_limit: { usual: null, full: 0, at: 512 * KIB }[e.target.value] ?? null })
                }
              >
                <option value="usual">{t("power.speed.usual")}</option>
                <option value="full">{t("power.speed.full")}</option>
                <option value="at">{t("power.speed.limited")}</option>
              </Select>
              {speed === "at" ? (
                <Input
                  dir="ltr"
                  type="number"
                  min={1}
                  className="w-28"
                  aria-label={t("power.speed.kb")}
                  title={t("power.speed.kb")}
                  value={Math.round((limit ?? 0) / KIB)}
                  onChange={(e) => onChange({ ...rules, speed_limit: Math.max(1, Math.round(Number(e.target.value) || 1)) * KIB })}
                />
              ) : null}
            </div>
          </Field>
          <Field label={t("power.sources")} htmlFor={`${id}-sources`}>
            <Select
              id={`${id}-sources`}
              value={chosen ? "only" : (sources as string)}
              onChange={(e) =>
                onChange({
                  ...rules,
                  sources: e.target.value === "only" ? connections.slice(0, 1).map((one) => one.key) : (e.target.value as "all"),
                })
              }
            >
              <option value="all">{t("power.sources.all")}</option>
              <option value="unmetered">{t("power.sources.unmetered")}</option>
              {connections.length || chosen ? <option value="only">{t("power.sources.chosen")}</option> : null}
            </Select>
          </Field>
          {chosen ? (
            <div className="grid content-end gap-1 text-sm">
              {connections.map((one) => (
                <label key={one.key} className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={chosen.includes(one.key)}
                    onChange={(e) =>
                      onChange({
                        ...rules,
                        sources: e.target.checked ? [...chosen, one.key] : chosen.filter((key) => key !== one.key),
                      })
                    }
                  />
                  <bdi>{one.name}</bdi>
                </label>
              ))}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

const EVERY = [...WEEK];
const NEW_WINDOW: Window = { name: "", enabled: true, days: EVERY, start: "01:00", end: "07:00", downloads: true, speed_limit: null, sources: "all" };
const NEW_CUT: Cut = { name: "", enabled: true, days: EVERY, date: "", start: "18:00", end: "20:00" };

function put<T extends { id?: string }>(rows: T[], row: T): T[] {
  return row.id && rows.some((item) => item.id === row.id)
    ? rows.map((item) => (item.id === row.id ? row : item))
    : [...rows, row];
}

function Entry({
  row,
  detail,
  onToggle,
  onEdit,
  onRemove,
}: {
  row: Window | Cut;
  detail: string;
  onToggle: (enabled: boolean) => void;
  onEdit: () => void;
  onRemove: () => void;
}) {
  const i18n = useI18n();
  const { t } = i18n;
  const date = "date" in row ? row.date : "";
  const days = row.days ?? [];
  const when = date || (days.length === 7 ? t("settings.schedules.days.every") : days.map((day) => dayName(i18n, day)).join(", "));
  const name = row.name || `${row.start}–${row.end}`;
  return (
    <li className="flex items-center gap-3 px-3 py-2 text-sm">
      <Switch aria-label={name} checked={row.enabled !== false} onCheckedChange={onToggle} />
      <div className="grid min-w-0 flex-1 gap-0.5">
        <span dir="auto" className="truncate font-medium">
          {name}
        </span>
        <span className="truncate text-xs text-muted-foreground">
          {when} · <bdi dir="ltr">{`${row.start}–${row.end}`}</bdi>
          {detail ? ` · ${detail}` : ""}
        </span>
      </div>
      <Button size="icon" variant="ghost" aria-label={t("power.edit")} title={t("power.edit")} onClick={onEdit}>
        <Pencil />
      </Button>
      <Button size="icon" variant="ghost" aria-label={t("action.remove")} title={t("action.remove")} onClick={onRemove}>
        <Trash2 />
      </Button>
    </li>
  );
}

interface EditorProps {
  table: Timetable;
  save: (changes: Partial<Timetable>, done?: () => void) => void;
  busy: boolean;
}

function Windows({ table, save, busy, connections }: EditorProps & { connections: Connection[] }) {
  const i18n = useI18n();
  const { t } = i18n;
  const [draft, setDraft] = useState<Window | null>(null);
  const windows = table.windows ?? [];
  const names = Object.fromEntries(connections.map((one) => [one.key, one.name]));
  return (
    <Section title={t("power.windows")} body={t("power.windows.body")}>
      {windows.length ? (
        <ul id="power-windows" className="divide-y rounded-md border">
          {windows.map((row) => (
            <Entry
              key={row.id}
              row={row}
              detail={rulesText(i18n, row, names)}
              onToggle={(enabled) => save({ windows: put(windows, { ...row, enabled }) })}
              onEdit={() => setDraft(row)}
              onRemove={() => save({ windows: windows.filter((item) => item.id !== row.id) })}
            />
          ))}
        </ul>
      ) : null}
      {draft ? (
        <form
          className="grid gap-3 rounded-md border p-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (draft.days?.length) save({ windows: put(windows, draft) }, () => setDraft(null));
          }}
        >
          <Field label={t("settings.schedules.name")} htmlFor="window-name">
            <Input id="window-name" dir="auto" maxLength={100} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
          </Field>
          <DayPicker value={draft.days ?? []} onChange={(days) => setDraft({ ...draft, days })} />
          <Times id="window" start={draft.start} end={draft.end} onChange={(values) => setDraft({ ...draft, ...values })} />
          <RulesFields id="window" rules={draft} connections={connections} onChange={(rules) => setDraft({ ...draft, ...rules })} />
          <div className="flex justify-end gap-2">
            <Button onClick={() => setDraft(null)}>{t("action.cancel")}</Button>
            <Button id="window-save" type="submit" variant="primary" disabled={busy || !draft.days?.length}>
              {t("power.save")}
            </Button>
          </div>
        </form>
      ) : (
        <Button id="window-add" className="justify-self-start" onClick={() => setDraft(NEW_WINDOW)}>
          <Plus />
          {t("power.windows.add")}
        </Button>
      )}
      <fieldset className="grid gap-3 border-t pt-4">
        <legend className="sr-only">{t("power.outside")}</legend>
        <p className="text-sm font-medium">{t("power.outside")}</p>
        <RulesFields id="outside" rules={table.outside ?? {}} connections={connections} onChange={(outside) => save({ outside })} />
      </fieldset>
    </Section>
  );
}

function Cuts({ power, table, save, busy }: EditorProps & { power: Power }) {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const refresh = () => client.invalidateQueries({ queryKey: POWER });
  const file = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState<Cut | null>(null);
  const load = useMutation({
    mutationFn: async (chosen: File) => {
      if (chosen.size > 1024 * 1024) throw new Error(t("power.cuts.too_large"));
      return api.importCuts(await chosen.text());
    },
    onSuccess: refresh,
  });
  const forget = useMutation({ mutationFn: api.removePowerProvider, onSuccess: refresh });
  const cuts = table.cuts ?? [];
  const once = !!draft && !draft.days?.length;
  return (
    <Section title={t("power.cuts")} body={t("power.cuts.body")}>
      {cuts.length ? (
        <ul id="power-cuts" className="max-h-80 divide-y overflow-y-auto rounded-md border">
          {cuts.map((row) => (
            <Entry
              key={row.id}
              row={row}
              detail=""
              onToggle={(enabled) => save({ cuts: put(cuts, { ...row, enabled }) })}
              onEdit={() => setDraft(row)}
              onRemove={() => save({ cuts: cuts.filter((item) => item.id !== row.id) })}
            />
          ))}
        </ul>
      ) : null}
      {draft ? (
        <form
          className="grid gap-3 rounded-md border p-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (draft.days?.length || draft.date) save({ cuts: put(cuts, draft) }, () => setDraft(null));
          }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t("settings.schedules.name")} htmlFor="cut-name">
              <Input id="cut-name" dir="auto" maxLength={100} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </Field>
            <Field label={t("power.repeats")} htmlFor="cut-repeats">
              <Select
                id="cut-repeats"
                value={once ? "once" : "weekly"}
                onChange={(e) =>
                  setDraft(e.target.value === "once" ? { ...draft, days: [] } : { ...draft, days: EVERY, date: "" })
                }
              >
                <option value="weekly">{t("power.repeats.weekly")}</option>
                <option value="once">{t("power.repeats.once")}</option>
              </Select>
            </Field>
          </div>
          {once ? (
            <Field label={t("power.date")} htmlFor="cut-date">
              <Input id="cut-date" type="date" dir="ltr" required value={draft.date} onChange={(e) => setDraft({ ...draft, date: e.target.value })} />
            </Field>
          ) : (
            <DayPicker
              value={draft.days ?? []}
              onChange={(days) => (days.length ? setDraft({ ...draft, days }) : undefined)}
            />
          )}
          <Times id="cut" start={draft.start} end={draft.end} onChange={(values) => setDraft({ ...draft, ...values })} />
          <div className="flex justify-end gap-2">
            <Button onClick={() => setDraft(null)}>{t("action.cancel")}</Button>
            <Button id="cut-save" type="submit" variant="primary" disabled={busy}>
              {t("power.save")}
            </Button>
          </div>
        </form>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button id="cut-add" onClick={() => setDraft(NEW_CUT)}>
            <Plus />
            {t("power.cuts.add")}
          </Button>
          <Button onClick={() => file.current?.click()} disabled={load.isPending}>
            <Upload />
            {t("power.cuts.import")}
          </Button>
          <input
            ref={file}
            id="cuts-file"
            type="file"
            accept=".ics,.json,text/calendar,application/json"
            className="hidden"
            onChange={(event) => {
              const chosen = event.target.files?.[0];
              event.target.value = "";
              if (chosen) load.mutate(chosen);
            }}
          />
        </div>
      )}
      {load.data ? (
        <p id="cuts-imported" role="status" className="text-sm text-muted-foreground">
          {t("power.cuts.imported", { added: load.data.added, skipped: load.data.skipped })}
        </p>
      ) : null}
      {load.error ? (
        <p role="alert" className="text-sm text-danger">
          {load.error.message}
        </p>
      ) : null}
      {power.providers.length ? (
        <div className="grid gap-1 border-t pt-4 text-sm">
          <p className="font-medium">{t("power.providers")}</p>
          {power.providers.map((provider) => (
            <div key={provider.name} className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate">
                <bdi>{provider.name}</bdi> ·{" "}
                {provider.error ? (
                  <span className="text-danger">{t("power.providers.error")}</span>
                ) : (
                  t("power.providers.cuts", { count: provider.cuts })
                )}
              </span>
              <Button
                size="icon"
                variant="ghost"
                aria-label={t("action.remove")}
                title={t("action.remove")}
                onClick={() => forget.mutate(provider.name)}
              >
                <Trash2 />
              </Button>
            </div>
          ))}
        </div>
      ) : null}
    </Section>
  );
}

function Count({ id, label, value, min, max, onSave }: { id: string; label: string; value: number; min: number; max: number; onSave: (value: number) => void }) {
  const [text, setText] = useState<string | null>(null);
  const commit = () => {
    const number = Math.round(Number(text));
    if (text?.trim() && Number.isFinite(number) && number !== value) onSave(Math.min(max, Math.max(min, number)));
    setText(null);
  };
  return (
    <Field label={label} htmlFor={id}>
      <Input
        id={id}
        dir="ltr"
        inputMode="numeric"
        value={text ?? String(value)}
        onChange={(e) => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => (e.key === "Enter" ? commit() : undefined)}
      />
    </Field>
  );
}

function Behaviour({ table, save }: EditorProps) {
  const { t } = useI18n();
  return (
    <Section title={t("power.behaviour")} body={t("power.behaviour.body")}>
      <div className="grid gap-3 sm:grid-cols-3">
        <Count id="power-before" label={t("power.before")} value={table.before_minutes ?? 5} min={0} max={120} onSave={(before_minutes) => save({ before_minutes })} />
        <Count id="power-after" label={t("power.after")} value={table.after_minutes ?? 2} min={0} max={120} onSave={(after_minutes) => save({ after_minutes })} />
        <Count id="power-low" label={t("power.low")} value={table.low_battery_percent ?? 20} min={1} max={90} onSave={(low_battery_percent) => save({ low_battery_percent })} />
      </div>
      <label className="flex items-center justify-between gap-4 text-sm">
        {t("power.pause_low")}
        <Switch checked={table.pause_on_low_battery !== false} onCheckedChange={(pause_on_low_battery) => save({ pause_on_low_battery })} />
      </label>
      <label className="flex items-center justify-between gap-4 text-sm">
        {t("power.pause_battery")}
        <Switch checked={table.pause_on_battery === true} onCheckedChange={(pause_on_battery) => save({ pause_on_battery })} />
      </label>
    </Section>
  );
}

function Now({ power, settle }: { power: Power; settle: (data: Power) => void }) {
  const i18n = useI18n();
  const { t } = i18n;
  const api = useApi();
  const { state } = power;
  const anyway = useMutation({ mutationFn: api.downloadAnyway, onSuccess: settle });
  const waits = holdText(i18n, state);
  const window = power.timetable.windows?.find((row) => row.id === state.window);
  const facts = [
    window ? t("power.now.window", { name: window.name || `${window.start}–${window.end}` }) : "",
    state.next_cut ? t("power.now.next_cut", { when: clock(i18n, state.next_cut) }) : "",
    state.on_battery === null ? "" : t(state.on_battery ? "power.now.battery" : "power.now.mains"),
    state.battery_percent === null ? "" : t("power.now.percent", { percent: state.battery_percent }),
  ].filter(Boolean);
  const Icon = waits ? ZapOff : Zap;
  return (
    <section id="power-now" data-hold={state.hold} className="flex items-center gap-3 rounded-lg border bg-card p-5">
      <Icon className={cn("size-5 shrink-0", waits ? "text-warning" : "text-success")} />
      <div className="grid min-w-0 flex-1 gap-0.5">
        <p role="status" className="font-medium">
          {waits ?? t(state.anyway ? "power.now.anyway" : "power.now.running")}
        </p>
        {facts.length ? <p className="text-sm text-muted-foreground">{facts.join(" · ")}</p> : null}
      </div>
      {state.hold ? (
        <Button id="power-anyway" disabled={anyway.isPending} onClick={() => anyway.mutate(!state.anyway)}>
          {t(state.anyway ? "power.wait" : "power.anyway")}
        </Button>
      ) : null}
    </section>
  );
}

export function PowerView() {
  const { t } = useI18n();
  const api = useApi();
  const { power, settle } = usePower();
  const sources = useQuery({ queryKey: SOURCES, queryFn: api.sources });
  const change = useMutation({ mutationFn: api.putPower, onSuccess: settle });
  const connections = (sources.data?.sources ?? [])
    .filter((row) => row.kind !== "guest")
    .map((row) => ({ key: row.key, name: row.name }));
  const table = power?.timetable;
  const save: EditorProps["save"] = (changes, done) => {
    if (table) change.mutate({ ...table, ...changes }, { onSuccess: done });
  };

  return (
    <div className="flex h-screen flex-col">
      <header className="flex items-center gap-3 border-b bg-card px-4 py-2.5">
        <Button asChild size="icon" variant="ghost" aria-label={t("nav.back")} title={t("nav.back")}>
          <Link href="/">
            <ArrowLeft className="rtl:-scale-x-100" />
          </Link>
        </Button>
        <h1 className="font-semibold">{t("nav.power")}</h1>
      </header>
      <main className="flex-1 overflow-y-auto">
        <div className="mx-auto grid max-w-3xl gap-5 p-6">
          {power && table ? (
            <>
              <Now power={power} settle={settle} />
              {change.error ? (
                <p role="alert" className="text-sm text-danger">
                  {change.error.message}
                </p>
              ) : null}
              <Section title={t("power.week")}>
                <Timeline power={power} />
              </Section>
              <Cuts power={power} table={table} save={save} busy={change.isPending} />
              <Windows table={table} save={save} busy={change.isPending} connections={connections} />
              <Behaviour table={table} save={save} busy={change.isPending} />
            </>
          ) : null}
        </div>
      </main>
    </div>
  );
}
