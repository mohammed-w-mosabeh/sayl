"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { UserPlus, UserRound } from "lucide-react";
import { useState } from "react";
import { Countdown, QrCode } from "@/components/phones";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { bytes } from "@/lib/format";
import { GUESTS, guestProblem, usedPercent, type GuestRow, type Guests } from "@/lib/guests";
import { useI18n } from "@/lib/i18n";
import { MIB, amount, shownAmount } from "@/lib/sources";

function InviteDialog({ state, onClose }: { state: Guests; onClose: () => void }) {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const [megabytes, setMegabytes] = useState(shownAmount(state.quota, MIB));
  const quota = amount(megabytes, MIB);
  const invite = useMutation({
    mutationFn: () => api.inviteGuests(quota),
    onSuccess: (data: Guests) => client.setQueryData(GUESTS, data),
  });
  const problem = invite.error ? guestProblem(invite.error.message) : null;
  const helping = state.guests.filter((guest) => guest.connected).length;

  return (
    <Dialog open onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent title={t("guests.invite")}>
        <form
          className="flex min-h-0 flex-col"
          onSubmit={(event) => {
            event.preventDefault();
            if (quota >= MIB) invite.mutate();
          }}
        >
          <div className="grid gap-4 overflow-y-auto px-5 py-4">
            {state.qr.length && state.expires_at ? (
              <>
                <p className="text-sm">{t("guests.scan")}</p>
                <QrCode rows={state.qr} label={t("guests.code")} />
                {state.urls.map((url) => (
                  <p key={url} dir="ltr" className="text-center font-mono text-xs break-all select-all">
                    {url}
                  </p>
                ))}
                <Countdown until={state.expires_at} left="guests.left" />
                <p id="guests-helping" role="status" className="text-center text-sm">
                  {t("guests.helping", { count: helping })}
                </p>
              </>
            ) : (
              <ul className="grid list-disc gap-1 ps-5 text-sm">
                <li>{t("guests.point.network")}</li>
                <li>{t("guests.point.links")}</li>
                <li>{t("guests.point.hash")}</li>
              </ul>
            )}
            <Field label={t("guests.quota")} htmlFor="guests-quota">
              <Input
                id="guests-quota"
                dir="ltr"
                inputMode="decimal"
                value={megabytes}
                onChange={(event) => setMegabytes(event.target.value)}
              />
            </Field>
            {invite.error ? (
              <p role="alert" className="text-sm text-danger">
                {problem ? t(problem) : invite.error.message}
              </p>
            ) : null}
          </div>
          <div className="flex justify-end gap-2 border-t px-5 py-3">
            <Button id="guests-close" onClick={onClose}>
              {t("action.close")}
            </Button>
            <Button type="submit" variant="primary" disabled={invite.isPending || quota < MIB}>
              {t(state.qr.length ? "guests.new_code" : "guests.show_code")}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Guest({ guest }: { guest: GuestRow }) {
  const i18n = useI18n();
  const { t } = i18n;
  const api = useApi();
  const client = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const refresh = () => client.invalidateQueries({ queryKey: GUESTS });
  const kick = useMutation({ mutationFn: () => api.kickGuest(guest.id), onSettled: refresh });
  const change = useMutation({
    mutationFn: (quota: number) => api.changeGuest(guest.id, quota),
    onSettled: refresh,
  });
  const commit = () => {
    const quota = draft === null ? 0 : amount(draft, MIB);
    if (quota >= MIB && quota !== guest.quota) change.mutate(quota);
    setDraft(null);
  };
  const filled = usedPercent(guest);
  const failed = kick.error ?? change.error;

  return (
    <li className="grid gap-3 rounded-md border p-4" data-guest={guest.name}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <UserRound className="size-4 text-muted-foreground" />
        <bdi className="font-medium">{guest.name}</bdi>
        <span className="text-sm text-muted-foreground">
          {t(guest.connected ? "guests.connected" : "guests.away")} · <bdi dir="ltr">{guest.address}</bdi>
        </span>
        <Button
          size="sm"
          className="ms-auto"
          data-action="kick"
          disabled={kick.isPending}
          onClick={() => kick.mutate()}
        >
          {t("guests.kick")}
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-3 text-sm tabular-nums">
        <span className="min-w-0 flex-1">
          {t("sources.session")}: {bytes(i18n, guest.used)} / {bytes(i18n, guest.quota)}
        </span>
        <label className="flex items-center gap-2">
          {t("guests.limit")}
          <Input
            dir="ltr"
            inputMode="decimal"
            className="h-8 w-24"
            value={draft ?? shownAmount(guest.quota, MIB)}
            onChange={(event) => setDraft(event.target.value)}
            onBlur={commit}
            onKeyDown={(event) => event.key === "Enter" && commit()}
          />
        </label>
      </div>
      <Progress label={t("sources.quota.used")} value={filled} tone={filled >= 100 ? "danger" : "primary"} />
      {failed ? <p className="text-sm text-danger">{failed.message}</p> : null}
    </li>
  );
}

/** Friends whose browsers help, with nothing to install. */
export function GuestsSection() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const state = useQuery({ queryKey: GUESTS, queryFn: api.guests, refetchInterval: 5000 }).data;
  const [inviting, setInviting] = useState(false);
  const stop = useMutation({
    mutationFn: api.stopGuests,
    onSettled: () => client.invalidateQueries({ queryKey: GUESTS }),
  });

  return (
    <Section title={t("guests.title")} body={t("guests.body")}>
      {state?.guests.length ? (
        <ul className="grid gap-3">
          {state.guests.map((guest) => (
            <Guest key={guest.id} guest={guest} />
          ))}
        </ul>
      ) : null}
      <div className="flex gap-2">
        <Button id="guests-invite" disabled={!state} onClick={() => setInviting(true)}>
          <UserPlus />
          {t("guests.invite")}
        </Button>
        {state?.open ? (
          <Button id="guests-stop" variant="ghost" disabled={stop.isPending} onClick={() => stop.mutate()}>
            {t("guests.stop")}
          </Button>
        ) : null}
      </div>
      {stop.error ? <p className="text-sm text-danger">{stop.error.message}</p> : null}
      {inviting && state ? <InviteDialog state={state} onClose={() => setInviting(false)} /> : null}
    </Section>
  );
}
