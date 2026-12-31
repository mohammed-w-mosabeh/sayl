"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Textarea } from "@/components/ui/input";
import { Checkbox, Switch } from "@/components/ui/switch";
import type { Api } from "@/lib/api/client";
import {
  CAPTURE,
  PASSTHROUGH,
  failures,
  hostLines,
  minutesLeft,
  needsConsent,
  problemKey,
  toggleBuiltin,
  trusted,
  type Capture,
} from "@/lib/capture";
import { useI18n } from "@/lib/i18n";
import { useUi } from "@/lib/prefs";
import { cn } from "@/lib/utils";

const DOT: Record<Capture["health"], string> = {
  on: "bg-success",
  off: "bg-muted-foreground",
  degraded: "bg-warning",
  dead: "bg-danger",
};

const CAN = ["capture.consent.can.1", "capture.consent.can.2"] as const;
const NEVER = ["capture.consent.never.1", "capture.consent.never.2"] as const;

/** Trust the certificate, then switch on. Nothing is switched on if no browser took it. */
async function installAndEnable(api: Api, system: boolean): Promise<Capture> {
  const report = await api.installCa(system);
  const failed = failures(report);
  if (failed.length && !trusted(await api.capture())) throw new Error(failed.join("\n"));
  return api.setCapture(true);
}

export function Consent({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const [system, setSystem] = useState(false);
  const accept = useMutation({
    mutationFn: () => installAndEnable(api, system),
    onSuccess: (status) => {
      client.setQueryData(CAPTURE, status);
      onClose();
    },
  });
  return (
    <Dialog open={open} onOpenChange={(next) => !next && !accept.isPending && onClose()}>
      <DialogContent title={t("capture.consent.title")} description={t("capture.consent.intro")}>
        <div className="grid gap-4 overflow-y-auto px-5 py-4 text-sm">
          <div className="grid gap-1">
            <h3 className="font-medium">{t("capture.consent.can")}</h3>
            <ul className="list-disc ps-5 text-muted-foreground">
              {CAN.map((key) => (
                <li key={key}>{t(key)}</li>
              ))}
            </ul>
          </div>
          <div className="grid gap-1">
            <h3 className="font-medium">{t("capture.consent.never")}</h3>
            <ul className="list-disc ps-5 text-muted-foreground">
              {NEVER.map((key) => (
                <li key={key}>{t(key)}</li>
              ))}
            </ul>
          </div>
          <p className="text-muted-foreground">{t("capture.consent.key")}</p>
          <label className="flex items-center gap-2">
            <Checkbox checked={system} onCheckedChange={(value) => setSystem(value === true)} />
            {t("capture.consent.system")}
          </label>
          {accept.error ? (
            <p role="alert" dir="ltr" className="whitespace-pre-line text-danger">
              {accept.error.message}
            </p>
          ) : null}
        </div>
        <div className="flex justify-end gap-2 border-t px-5 py-3">
          <Button onClick={onClose} disabled={accept.isPending}>
            {t("action.cancel")}
          </Button>
          <Button id="capture-accept" variant="primary" disabled={accept.isPending} onClick={() => accept.mutate()}>
            {t("capture.consent.accept")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function Uninstall({ disabled }: { disabled: boolean }) {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const remove = useMutation({
    mutationFn: async () => {
      const failed = failures(await api.uninstallCapture());
      if (failed.length) throw new Error(failed.join("\n"));
    },
    onSuccess: () => setOpen(false),
    onSettled: () => client.invalidateQueries({ queryKey: CAPTURE }),
  });
  return (
    <>
      <Button id="capture-remove" size="sm" disabled={disabled} onClick={() => setOpen(true)}>
        {t("capture.remove")}
      </Button>
      <Dialog open={open} onOpenChange={(next) => !remove.isPending && setOpen(next)}>
        <DialogContent title={t("capture.remove")} description={t("capture.remove.body")}>
          {remove.error ? (
            <p role="alert" dir="ltr" className="whitespace-pre-line px-5 py-4 text-sm text-danger">
              {remove.error.message}
            </p>
          ) : null}
          <div className="flex justify-end gap-2 px-5 py-3">
            <Button disabled={remove.isPending} onClick={() => setOpen(false)}>
              {t("action.cancel")}
            </Button>
            <Button
              id="capture-remove-confirm"
              variant="danger"
              disabled={remove.isPending}
              onClick={() => remove.mutate()}
            >
              {t("capture.remove.confirm")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}

function PassthroughEditor() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const list = useQuery({ queryKey: PASSTHROUGH, queryFn: api.passthrough });
  const [draft, setDraft] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: ({ user, off }: { user: string[]; off: string[] }) => api.setPassthrough(user, off),
    onSuccess: (data) => client.setQueryData(PASSTHROUGH, data),
  });
  const forget = useMutation({
    mutationFn: api.forgetBypass,
    onSettled: () => client.invalidateQueries({ queryKey: PASSTHROUGH }),
  });
  if (!list.data) return null;
  const data = list.data;
  const off = data.builtin.filter((item) => !item.enabled).map((item) => item.host);

  return (
    <div className="grid gap-4 border-t pt-4">
      <form
        className="grid gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate({ user: hostLines(draft ?? ""), off }, { onSuccess: () => setDraft(null) });
        }}
      >
        <Field label={t("capture.passthrough")} htmlFor="capture-hosts" hint={t("capture.passthrough.hint")}>
          <Textarea
            id="capture-hosts"
            dir="ltr"
            rows={3}
            value={draft ?? data.user.join("\n")}
            onChange={(event) => setDraft(event.target.value)}
          />
        </Field>
        <div>
          <Button type="submit" size="sm" disabled={draft === null || save.isPending}>
            {t("action.save")}
          </Button>
        </div>
        {save.error ? (
          <p role="alert" dir="ltr" className="text-sm text-danger">
            {save.error.message}
          </p>
        ) : null}
      </form>
      {data.temporary.length ? (
        <div className="grid gap-1">
          <h3 className="text-sm font-medium">{t("capture.temporary")}</h3>
          <ul className="grid gap-1 text-sm">
            {data.temporary.map((item) => (
              <li key={item.host} className="flex items-center justify-between gap-3">
                <span className="min-w-0">
                  <bdi dir="ltr" className="break-all">
                    {item.host}
                  </bdi>{" "}
                  <span className="text-muted-foreground">
                    {t("capture.temporary.left", { minutes: String(minutesLeft(item.until)) })}
                  </span>
                </span>
                <Button size="sm" disabled={forget.isPending} onClick={() => forget.mutate(item.host)}>
                  {t("capture.temporary.forget")}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <details className="text-sm">
        <summary className="cursor-pointer font-medium">{t("capture.builtin")}</summary>
        <ul className="mt-2 grid gap-2">
          {data.builtin.map((item) => (
            <li key={item.host}>
              <label className="flex items-center justify-between gap-4">
                <bdi dir="ltr">{item.host}</bdi>
                <Switch
                  checked={item.enabled}
                  disabled={item.locked || save.isPending}
                  onCheckedChange={(enabled) =>
                    save.mutate({ user: data.user, off: toggleBuiltin(data, item.host, enabled) })
                  }
                />
              </label>
            </li>
          ))}
          {data.config.map((host) => (
            <li key={`config-${host}`} className="flex justify-between gap-4 text-muted-foreground">
              <bdi dir="ltr">{host}</bdi>
              <bdi dir="ltr">config.toml</bdi>
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

/** The capture switch, what state it is in, the hosts it leaves alone, and full removal. */
export function CaptureSection() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const asked = useUi((state) => state.captureConsent);
  const ask = useUi((state) => state.askCaptureConsent);
  const status = useQuery({ queryKey: CAPTURE, queryFn: api.capture, refetchInterval: 10_000 });
  const change = useMutation({
    mutationFn: api.setCapture,
    onSuccess: (data) => client.setQueryData(CAPTURE, data),
  });
  const capture = status.data;
  const problem = capture ? problemKey(capture) : null;
  const error = change.error ?? status.error;

  return (
    <Section title={t("capture.title")} body={t("capture.body")}>
      {capture ? (
        <>
          <label className="flex items-center justify-between gap-4 text-sm">
            {t("capture.enable")}
            <Switch
              id="capture-switch"
              checked={capture.enabled}
              disabled={change.isPending}
              onCheckedChange={(on) => (needsConsent(capture, on) ? ask(true) : change.mutate(on))}
            />
          </label>
          <div role="status" className="grid gap-1 text-sm">
            <p className="flex items-center gap-2">
              <span aria-hidden className={cn("size-2 rounded-full", DOT[capture.health])} />
              <span id="capture-health" data-health={capture.health}>
                {t(`capture.health.${capture.health}`)}
              </span>
            </p>
            {problem ? <p className="text-muted-foreground">{t(problem)}</p> : null}
            {capture.error ? (
              <p dir="ltr" className="break-words text-start text-muted-foreground">
                {capture.error}
              </p>
            ) : null}
          </div>
          <div className="flex flex-wrap gap-3">
            {capture.enabled && !trusted(capture) ? (
              <Button size="sm" variant="primary" onClick={() => ask(true)}>
                {t("capture.install")}
              </Button>
            ) : null}
            <Uninstall disabled={!capture.ca && !capture.enabled && !capture.system_proxy} />
          </div>
          <PassthroughEditor />
        </>
      ) : null}
      {error ? (
        <p role="alert" className="text-sm text-danger">
          {error.message}
        </p>
      ) : null}
      <Consent open={asked} onClose={() => ask(false)} />
    </Section>
  );
}
