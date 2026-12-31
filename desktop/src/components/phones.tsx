"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Smartphone } from "lucide-react";
import { useEffect, useState } from "react";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { DOWNLOADS } from "@/lib/events";
import { dateTime, duration } from "@/lib/format";
import { useI18n, type Key } from "@/lib/i18n";
import {
  newlyPaired,
  PHONES,
  problemKey,
  qrPath,
  secondsLeft,
  type Offer,
  type PhoneRow,
} from "@/lib/phones";
import { useUi } from "@/lib/prefs";

export function usePhones() {
  const api = useApi();
  return useQuery({ queryKey: PHONES, queryFn: api.phones });
}

/** Black on white in both themes: many scanners cannot read an inverted code. */
export function QrCode({ rows, label }: { rows: string[]; label: string }) {
  const { path, side } = qrPath(rows);
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${side} ${side}`}
      shapeRendering="crispEdges"
      className="mx-auto size-72 rounded-md bg-white"
    >
      <path d={path} fill="#000" />
    </svg>
  );
}

export function Countdown({ until, left: text = "phones.pair.left" }: { until: number; left?: Key }) {
  const i18n = useI18n();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const left = secondsLeft(until, now);
  return (
    <p className="text-center text-sm text-muted-foreground tabular-nums">
      {left ? i18n.t(text, { time: duration(i18n, left) }) : i18n.t("phones.pair.expired")}
    </p>
  );
}

export function PairDialog({ before, onClose }: { before: PhoneRow[]; onClose: () => void }) {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const phones = usePhones();
  const [offer, setOffer] = useState<Offer | null>(null);
  const start = useMutation({ mutationFn: api.startPairing, onSuccess: setOffer });
  const { mutate } = start;
  useEffect(() => mutate(), [mutate]);

  const paired = offer ? newlyPaired(before, phones.data?.phones ?? []) : null;
  const close = () => {
    if (!paired) {
      void api.stopPairing().finally(() => client.invalidateQueries({ queryKey: PHONES }));
    }
    onClose();
  };
  const problem = start.error ? problemKey(start.error.message) : null;

  return (
    <Dialog open onOpenChange={(open) => (open ? undefined : close())}>
      <DialogContent title={t("phones.pair")}>
        <div className="grid gap-4 overflow-y-auto px-5 py-4" aria-live="polite">
          {paired ? (
            <p id="phone-paired" className="flex items-center gap-2 py-6 text-sm">
              <CheckCircle2 className="size-5 text-success" />
              {t("phones.pair.done", { name: paired.name })}
            </p>
          ) : start.error ? (
            <p className="text-sm text-danger">{problem ? t(problem) : start.error.message}</p>
          ) : offer ? (
            <>
              <ol className="grid list-decimal gap-1 ps-5 text-sm">
                <li>{t("phones.pair.step1")}</li>
                <li>{t("phones.pair.step2")}</li>
              </ol>
              <QrCode rows={offer.qr} label={t("phones.pair.code")} />
              <Countdown until={offer.expires_at} />
              <p className="text-xs text-muted-foreground">{t("phones.pair.secret")}</p>
            </>
          ) : null}
        </div>
        <div className="flex justify-end gap-2 border-t px-5 py-3">
          {offer && !paired ? (
            <Button onClick={() => mutate()} disabled={start.isPending}>
              {t("phones.pair.again")}
            </Button>
          ) : null}
          <Button id="phone-pair-close" variant="primary" onClick={close}>
            {paired ? t("action.close") : t("action.cancel")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function Phone({ phone }: { phone: PhoneRow }) {
  const i18n = useI18n();
  const { t } = i18n;
  const api = useApi();
  const client = useQueryClient();
  const [asking, setAsking] = useState(false);
  const refresh = () => client.invalidateQueries({ queryKey: PHONES });
  const change = useMutation({
    mutationFn: (auto_start: boolean) => api.changePhone(phone.id, { auto_start }),
    onSettled: refresh,
  });
  const forget = useMutation({ mutationFn: () => api.forgetPhone(phone.id), onSettled: refresh });
  const failed = change.error ?? forget.error;

  return (
    <li className="grid gap-3 rounded-md border p-4" data-phone={phone.name}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Smartphone className="size-4 text-muted-foreground" />
        <bdi className="font-medium">{phone.name}</bdi>
        <span className="text-sm text-muted-foreground">
          {phone.connected
            ? t("phones.connected")
            : phone.last_seen
              ? t("phones.last_seen", { time: dateTime(i18n, phone.last_seen) })
              : t("phones.never_seen")}
        </span>
        <span className="ms-auto flex gap-2">
          {asking ? (
            <>
              <Button size="sm" onClick={() => setAsking(false)}>
                {t("action.cancel")}
              </Button>
              <Button
                size="sm"
                variant="danger"
                data-action="confirm-remove"
                disabled={forget.isPending}
                onClick={() => forget.mutate()}
              >
                {t("phones.remove.confirm")}
              </Button>
            </>
          ) : (
            <Button size="sm" data-action="remove" onClick={() => setAsking(true)}>
              {t("phones.remove")}
            </Button>
          )}
        </span>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <Switch
          checked={phone.auto_start}
          disabled={change.isPending}
          onCheckedChange={(checked) => change.mutate(checked)}
        />
        {t("phones.auto_start")}
      </label>
      {failed ? <p className="text-sm text-danger">{failed.message}</p> : null}
    </li>
  );
}

export function PhonesSection() {
  const { t } = useI18n();
  const phones = usePhones();
  /** The phones known when the dialog opened, or null while it is closed. */
  const [before, setBefore] = useState<PhoneRow[] | null>(null);
  const rows = phones.data?.phones ?? [];
  const problem = rows.length && phones.data?.problem ? problemKey(phones.data.problem) : null;

  return (
    <Section title={t("phones.title")} body={t("phones.body")}>
      {rows.length ? (
        <ul className="grid gap-3">
          {rows.map((phone) => (
            <Phone key={phone.id} phone={phone} />
          ))}
        </ul>
      ) : null}
      {problem ? <p className="text-sm text-warning-text">{t(problem)}</p> : null}
      {phones.data?.addresses.length ? (
        <p className="text-sm text-muted-foreground">
          {t("phones.listening")}{" "}
          <bdi dir="ltr">
            {phones.data.addresses.join(", ")} ({phones.data.port})
          </bdi>
        </p>
      ) : null}
      <div>
        <Button id="phone-pair" disabled={!phones.data} onClick={() => setBefore(rows)}>
          <Smartphone />
          {t("phones.pair")}
        </Button>
      </div>
      {before ? <PairDialog before={before} onClose={() => setBefore(null)} /> : null}
    </Section>
  );
}

/** Links a phone sent that wait for an answer, above the downloads list. */
export function PhoneLinksBanner() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const openAdd = useUi((state) => state.openAdd);
  const links = usePhones().data?.links ?? [];
  const settle = () => {
    void client.invalidateQueries({ queryKey: PHONES });
    void client.invalidateQueries({ queryKey: DOWNLOADS });
  };
  const accept = useMutation({
    mutationFn: () => api.acceptLinks(links.map((link) => link.id)),
    onSettled: settle,
  });
  const dismiss = useMutation({
    mutationFn: () => Promise.all(links.map((link) => api.dismissLink(link.id))),
    onSettled: settle,
  });
  const first = links[0];
  if (!first) return null;
  const busy = accept.isPending || dismiss.isPending;
  const failed = accept.error ?? dismiss.error;

  return (
    <div role="status" id="phone-links" className="flex items-center gap-3 border-b bg-accent px-4 py-2 text-sm">
      <Smartphone className="size-4 shrink-0" />
      <span className="min-w-0 flex-1 truncate">
        {failed
          ? failed.message
          : links.length === 1
            ? t("phones.links.one", { name: first.phone })
            : t("phones.links.many", { count: links.length })}
        {links.length === 1 && !failed ? (
          <>
            {" "}
            <bdi dir="ltr" className="text-muted-foreground">
              {first.url}
            </bdi>
          </>
        ) : null}
      </span>
      <Button size="sm" disabled={busy} onClick={() => openAdd(first.url, first.id)}>
        {t("phones.links.review")}
      </Button>
      <Button size="sm" variant="primary" disabled={busy} onClick={() => accept.mutate()}>
        {links.length === 1 ? t("phones.links.download") : t("phones.links.download_all")}
      </Button>
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => dismiss.mutate()}>
        {t("phones.links.dismiss")}
      </Button>
    </div>
  );
}
