"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowUp, FolderOpen, Pencil, Plus, Trash2, Undo2, Upload } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  AFTER,
  conditions,
  draftOf,
  fileName,
  isComplete,
  JOURNAL,
  NEW_RULE,
  ruleOf,
  rulesIn,
  type After,
  type AfterOptions,
  type Draft,
  type Entry,
  type Preview,
  type Rule,
} from "@/lib/after";
import { inTauri } from "@/lib/api/connection";
import { DOWNLOADS } from "@/lib/events";
import { dateTime } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { pickFolder } from "@/lib/native";

interface EditorProps {
  options: AfterOptions;
  save: (changes: Partial<AfterOptions>, done?: () => void) => void;
  busy: boolean;
}

function Problem({ error }: { error: Error | null }) {
  return error ? (
    <p role="alert" className="text-sm text-danger">
      {error.message}
    </p>
  ) : null;
}

function Path({ children }: { children: string }) {
  return (
    <bdi dir="ltr" className="font-mono text-xs break-all">
      {children}
    </bdi>
  );
}

function Steps({ after, options, save }: EditorProps & { after: After }) {
  const { t } = useI18n();
  const needs = Object.entries(after.needs);
  const missing = [...new Set(needs.map(([, what]) => what))];
  return (
    <Section title={t("after.steps")} body={t("after.steps.body")}>
      <label className="flex items-center justify-between gap-4 text-sm">
        {t("after.find")}
        <Switch
          id="after-find"
          checked={options.find_checksums !== false}
          onCheckedChange={(find_checksums) => save({ find_checksums })}
        />
      </label>
      <label className="flex items-center justify-between gap-4 text-sm">
        {t("after.extract")}
        <Switch id="after-extract" checked={options.extract === true} onCheckedChange={(extract) => save({ extract })} />
      </label>
      <label className="flex items-center justify-between gap-4 text-sm">
        {t("after.trash")}
        <Switch
          id="after-trash"
          checked={options.trash_archive === true}
          onCheckedChange={(trash_archive) => save({ trash_archive })}
        />
      </label>
      {missing.map((what) => (
        <p key={what} className="text-xs text-muted-foreground">
          {t("after.needs", {
            formats: needs
              .filter(([, needed]) => needed === what)
              .map(([ending]) => ending)
              .join(", "),
            what,
          })}
        </p>
      ))}
    </Section>
  );
}

// Preview

function PreviewList({ rows }: { rows: Preview[] }) {
  const { t } = useI18n();
  const moves = rows.filter((row) => row.outcome === "move");
  const rest = rows.filter((row) => row.outcome !== "move");
  const slow = [...new Set(rows.flatMap((row) => row.slow))];
  if (!rows.length) return <p className="text-sm text-muted-foreground">{t("after.preview.none")}</p>;
  return (
    <div className="grid gap-3 text-sm">
      {slow.length ? <p className="text-warning-text">{t("after.preview.slow", { names: slow.join(", ") })}</p> : null}
      {moves.length ? (
        <ul className="preview-moves max-h-72 divide-y overflow-y-auto rounded-md border">
          {moves.map((row) => (
            <li key={row.id} className="grid gap-0.5 px-3 py-2">
              <span dir="auto" className="truncate font-medium">
                {row.filename}
              </span>
              <span className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
                <ArrowLeft className="size-3.5 shrink-0 ltr:-scale-x-100" aria-hidden />
                <Path>{row.to}</Path>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {rest.length ? (
        <details>
          <summary className="cursor-pointer text-muted-foreground">{t("after.preview.stay", { count: rest.length })}</summary>
          <ul className="mt-2 max-h-72 divide-y overflow-y-auto rounded-md border">
            {rest.map((row) => (
              <li key={row.id} className="flex items-center justify-between gap-3 px-3 py-2">
                <span dir="auto" className="min-w-0 truncate">
                  {row.filename}
                </span>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {row.outcome === "move" ? "" : t(`after.outcome.${row.outcome}`)}
                </span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

/** The saved rules on the downloads that are already here, and a button to do it. */
function SortNow() {
  const { t } = useI18n();
  const api = useApi();
  const preview = useMutation({ mutationFn: () => api.previewRules() });
  const moves = (preview.data ?? []).filter((row) => row.outcome === "move");
  const sort = useMutation({
    mutationFn: () => api.sortNow(moves.map((row) => row.id)),
    onSuccess: () => preview.reset(),
  });
  return (
    <Section title={t("after.preview")} body={t("after.preview.body")}>
      {preview.data ? <PreviewList rows={preview.data} /> : null}
      <div className="flex flex-wrap gap-2">
        <Button id="preview-show" disabled={preview.isPending} onClick={() => preview.mutate()}>
          {t("after.preview.show")}
        </Button>
        {moves.length ? (
          <Button id="preview-move" variant="primary" disabled={sort.isPending} onClick={() => sort.mutate()}>
            {t("after.preview.move", { count: moves.length })}
          </Button>
        ) : null}
      </div>
      <Problem error={preview.error ?? sort.error} />
    </Section>
  );
}

// Rules

function withDraft(rules: Rule[], draft: Draft): Rule[] {
  const rule = ruleOf(draft);
  return rule.id ? rules.map((row) => (row.id === rule.id ? rule : row)) : [...rules, rule];
}

function RuleForm({ rules, start, save, busy, close }: { rules: Rule[]; start: Draft; close: () => void } & Omit<EditorProps, "options">) {
  const { t } = useI18n();
  const api = useApi();
  const [draft, setDraft] = useState(start);
  const preview = useMutation({ mutationFn: () => api.previewRules(withDraft(rules, { ...draft, enabled: true })) });
  const complete = isComplete(draft);
  const text = (name: Exclude<keyof Draft, "enabled">, extra: Partial<React.ComponentProps<typeof Input>> = {}) => (
    <Input
      id={`rule-${name}`}
      dir="ltr"
      spellCheck={false}
      value={draft[name] ?? ""}
      onChange={(event) => setDraft({ ...draft, [name]: event.target.value })}
      {...extra}
    />
  );
  return (
    <form
      id="rule-form"
      className="grid gap-3 rounded-md border p-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (complete) save({ rules: withDraft(rules, draft) }, close);
      }}
    >
      <Field label={t("settings.schedules.name")} htmlFor="rule-name">
        {text("name", { dir: "auto", maxLength: 100 })}
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label={t("after.rule.types")} htmlFor="rule-types" hint={t("after.rule.types.hint")}>
          {text("types")}
        </Field>
        <Field label={t("after.rule.sites")} htmlFor="rule-sites" hint={t("after.rule.sites.hint")}>
          {text("sites")}
        </Field>
        <Field label={t("after.rule.min")} htmlFor="rule-min">
          {text("min", { type: "number", min: 0, step: "any" })}
        </Field>
        <Field label={t("after.rule.max")} htmlFor="rule-max">
          {text("max", { type: "number", min: 0, step: "any" })}
        </Field>
      </div>
      <Field label={t("after.rule.name")} htmlFor="rule-pattern">
        {text("pattern", { maxLength: 500, className: "font-mono" })}
      </Field>
      <Field label={t("after.rule.folder")} htmlFor="rule-folder">
        <div className="flex gap-2">
          {text("folder", { required: true, placeholder: "~/Downloads/ISOs" })}
          {inTauri() ? (
            <Button
              size="icon"
              aria-label={t("action.browse")}
              title={t("action.browse")}
              onClick={() =>
                void pickFolder(draft.folder).then((folder) => {
                  if (folder) setDraft((now) => ({ ...now, folder }));
                })
              }
            >
              <FolderOpen />
            </Button>
          ) : null}
        </div>
      </Field>
      {preview.data ? <PreviewList rows={preview.data} /> : null}
      <Problem error={preview.error} />
      <div className="flex flex-wrap justify-end gap-2">
        <Button id="rule-preview" className="me-auto" disabled={!complete || preview.isPending} onClick={() => preview.mutate()}>
          {t("after.preview.show")}
        </Button>
        <Button onClick={close}>{t("action.cancel")}</Button>
        <Button id="rule-save" type="submit" variant="primary" disabled={busy || !complete}>
          {t("power.save")}
        </Button>
      </div>
    </form>
  );
}

function Rules({ options, save, busy }: EditorProps) {
  const i18n = useI18n();
  const { t } = i18n;
  const file = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [badFile, setBadFile] = useState(false);
  const rules = options.rules ?? [];
  const load = async (chosen: File) => {
    const found = chosen.size > 1024 * 1024 ? null : rulesIn(await chosen.text());
    setBadFile(!found);
    if (found) save({ rules: [...rules, ...found] });
  };
  return (
    <Section title={t("after.rules")} body={t("after.rules.body")}>
      {rules.length ? (
        <ol id="rules" className="divide-y rounded-md border">
          {rules.map((rule, index) => {
            const name = rule.name || fileName(rule.move_to);
            return (
              <li key={rule.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                <Switch
                  aria-label={name}
                  checked={rule.enabled !== false}
                  onCheckedChange={(enabled) => save({ rules: rules.map((row) => (row === rule ? { ...row, enabled } : row)) })}
                />
                <div className="grid min-w-0 flex-1 gap-0.5 ps-1">
                  <span dir="auto" className="truncate font-medium">
                    {name}
                  </span>
                  <span className="truncate text-xs text-muted-foreground">
                    <bdi>{conditions(i18n, rule)}</bdi> · <Path>{rule.move_to}</Path>
                  </span>
                </div>
                <Button
                  size="icon"
                  variant="ghost"
                  disabled={index === 0}
                  aria-label={t("after.rules.up")}
                  title={t("after.rules.up")}
                  onClick={() => save({ rules: rules.toSpliced(index, 1).toSpliced(index - 1, 0, rule) })}
                >
                  <ArrowUp />
                </Button>
                <Button size="icon" variant="ghost" aria-label={t("power.edit")} title={t("power.edit")} onClick={() => setDraft(draftOf(rule))}>
                  <Pencil />
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={t("action.remove")}
                  title={t("action.remove")}
                  onClick={() => save({ rules: rules.filter((row) => row !== rule) })}
                >
                  <Trash2 />
                </Button>
              </li>
            );
          })}
        </ol>
      ) : null}
      {draft ? (
        <RuleForm key={draft.id ?? "new"} rules={rules} start={draft} save={save} busy={busy} close={() => setDraft(null)} />
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button id="rule-add" onClick={() => setDraft(NEW_RULE)}>
            <Plus />
            {t("after.rules.add")}
          </Button>
          <Button onClick={() => file.current?.click()}>
            <Upload />
            {t("after.rules.import")}
          </Button>
          <input
            ref={file}
            id="rules-file"
            type="file"
            accept=".json,application/json"
            className="hidden"
            onChange={(event) => {
              const chosen = event.target.files?.[0];
              event.target.value = "";
              if (chosen) void load(chosen);
            }}
          />
        </div>
      )}
      {badFile ? <Problem error={new Error(t("after.rules.bad_file"))} /> : null}
    </Section>
  );
}

// Journal

function JournalRow({ entry, busy, undo }: { entry: Entry; busy: boolean; undo: () => void }) {
  const i18n = useI18n();
  const { t } = i18n;
  return (
    <li data-action={entry.action} data-state={entry.state} className="flex items-center gap-3 px-3 py-2 text-sm">
      <div className="grid min-w-0 flex-1 gap-0.5">
        <span dir="auto" className="truncate font-medium">
          {fileName(entry.source)}
        </span>
        <span className="text-xs text-muted-foreground">
          {t(`after.action.${entry.action}`)}
          {entry.state === "done" ? "" : ` · ${t(`after.state.${entry.state}`)}`}
          {entry.rule ? (
            <>
              {" · "}
              <bdi>{entry.rule}</bdi>
            </>
          ) : null}
          {" · "}
          {dateTime(i18n, entry.created_at)}
        </span>
        {entry.error ? (
          <span dir="auto" className="text-xs text-danger">
            {entry.error}
          </span>
        ) : entry.target && entry.action !== "trash" && entry.state !== "planned" ? (
          <Path>{entry.target}</Path>
        ) : null}
      </div>
      {entry.state === "done" ? (
        <Button size="sm" disabled={busy} onClick={undo}>
          <Undo2 />
          {t("after.undo")}
        </Button>
      ) : null}
    </li>
  );
}

function Journal() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const journal = useQuery({ queryKey: JOURNAL, queryFn: api.journal });
  const undo = useMutation({
    mutationFn: api.undo,
    onSettled: () => {
      void client.invalidateQueries({ queryKey: JOURNAL });
      void client.invalidateQueries({ queryKey: DOWNLOADS });
    },
  });
  return (
    <Section title={t("after.journal")} body={t("after.journal.body")}>
      <Problem error={undo.error} />
      {journal.data?.length ? (
        <ul id="journal" tabIndex={0} className="max-h-96 divide-y overflow-y-auto rounded-md border">
          {journal.data.map((entry) => (
            <JournalRow key={entry.id} entry={entry} busy={undo.isPending} undo={() => undo.mutate(entry.id)} />
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">{t("after.journal.none")}</p>
      )}
    </Section>
  );
}

export function AfterView() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const after = useQuery({ queryKey: AFTER, queryFn: api.after });
  const change = useMutation({
    mutationFn: api.putAfter,
    onSuccess: (data) => client.setQueryData(AFTER, data),
  });
  const options = after.data?.options;
  const save: EditorProps["save"] = (changes, done) => {
    if (options) change.mutate({ ...options, ...changes }, { onSuccess: done });
  };
  return (
    <div className="flex h-screen flex-col">
      <header className="flex items-center gap-3 border-b bg-card px-4 py-2.5">
        <Button asChild size="icon" variant="ghost" aria-label={t("nav.back")} title={t("nav.back")}>
          <Link href="/">
            <ArrowLeft className="rtl:-scale-x-100" />
          </Link>
        </Button>
        <h1 className="font-semibold">{t("nav.after")}</h1>
      </header>
      <main className="flex-1 overflow-y-auto">
        <div className="mx-auto grid max-w-3xl gap-5 p-6">
          <Problem error={change.error} />
          {after.data && options ? (
            <>
              <Steps after={after.data} options={options} save={save} busy={change.isPending} />
              <Rules options={options} save={save} busy={change.isPending} />
              <SortNow />
              <Journal />
            </>
          ) : null}
        </div>
      </main>
    </div>
  );
}
