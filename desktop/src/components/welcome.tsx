"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Clipboard, Globe, Smartphone, type LucideIcon } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Consent } from "@/components/capture";
import { PairDialog, usePhones } from "@/components/phones";
import { useApi } from "@/components/providers";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { CAPTURE } from "@/lib/capture";
import { DOWNLOADS } from "@/lib/events";
import { languages, useI18n, type Language } from "@/lib/i18n";
import type { PhoneRow } from "@/lib/phones";
import { useUi } from "@/lib/prefs";

function Way({ icon: Icon, title, body, children }: { icon: LucideIcon; title: string; body: string; children: ReactNode }) {
  return (
    <li className="flex items-start gap-3 rounded-md border p-4">
      <Icon aria-hidden className="mt-0.5 size-5 shrink-0 text-primary" />
      <div className="grid min-w-0 flex-1 gap-1">
        <h3 className="text-sm font-medium">{title}</h3>
        <p className="text-sm text-muted-foreground">{body}</p>
        <div className="mt-1 flex min-h-8 flex-wrap items-center gap-2 text-sm">{children}</div>
      </div>
    </li>
  );
}

/** Opens by itself once: for somebody who has no downloads and has not seen it. */
function useFirstRun(): void {
  const api = useApi();
  const ready = useUi((state) => state.prefsReady);
  const welcomed = useUi((state) => state.prefs.welcomed);
  const show = useUi((state) => state.showIntro);
  const fresh = ready && !welcomed;
  const downloads = useQuery({ queryKey: DOWNLOADS, queryFn: api.downloads, enabled: fresh });
  const none = downloads.data?.length === 0;
  useEffect(() => {
    if (fresh && none) show(true);
  }, [fresh, none, show]);
}

function Intro({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const language = useUi((state) => state.prefs.language);
  const setPrefs = useUi((state) => state.setPrefs);
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const info = useQuery({ queryKey: ["info"], queryFn: api.info });
  const capture = useQuery({ queryKey: CAPTURE, queryFn: api.capture });
  const phones = usePhones();
  const [consent, setConsent] = useState(false);
  const [pairing, setPairing] = useState<PhoneRow[] | null>(null);
  const watch = useMutation({
    mutationFn: (enabled: boolean) => api.putSettings({ clipboard_enabled: enabled }),
    onSuccess: (data) => client.setQueryData(["settings"], data),
    onSettled: () => client.invalidateQueries({ queryKey: ["info"] }),
  });
  const paired = phones.data?.phones ?? [];

  if (consent) return <Consent open onClose={() => setConsent(false)} />;
  if (pairing) return <PairDialog before={pairing} onClose={() => setPairing(null)} />;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent id="welcome" title={t("welcome.title")} description={t("welcome.body")}>
        <div className="grid gap-4 overflow-y-auto px-5 py-4">
          <ul className="grid gap-3">
            <Way icon={Clipboard} title={t("welcome.copy")} body={t("welcome.copy.body")}>
              <label className="flex items-center gap-2">
                <Switch
                  id="welcome-clipboard"
                  checked={settings.data?.clipboard_enabled !== false}
                  disabled={!settings.data || watch.isPending}
                  onCheckedChange={(enabled) => watch.mutate(enabled)}
                />
                {t("settings.clipboard.enabled")}
              </label>
              {info.data?.clipboard === "unavailable" ? (
                <p className="w-full text-warning-text">{t("welcome.copy.unavailable")}</p>
              ) : null}
            </Way>
            <Way icon={Globe} title={t("welcome.capture")} body={t("welcome.capture.body")}>
              {capture.data?.enabled ? (
                <span id="welcome-capture-state">{t(`capture.health.${capture.data.health}`)}</span>
              ) : (
                <Button id="welcome-capture" size="sm" disabled={!capture.data} onClick={() => setConsent(true)}>
                  {t("welcome.capture.set_up")}
                </Button>
              )}
            </Way>
            <Way icon={Smartphone} title={t("welcome.phone")} body={t("welcome.phone.body")}>
              {paired.length ? <bdi>{paired.map((phone) => phone.name).join(", ")}</bdi> : null}
              <Button id="welcome-phone" size="sm" disabled={!phones.data} onClick={() => setPairing(paired)}>
                {t("phones.pair")}
              </Button>
            </Way>
          </ul>
          {watch.error ? (
            <p role="alert" className="text-sm text-danger">
              {watch.error.message}
            </p>
          ) : null}
        </div>
        <div className="flex items-center justify-between gap-3 border-t px-5 py-3">
          <Select
            id="welcome-language"
            aria-label={t("settings.language")}
            className="w-auto"
            value={language}
            onChange={(event) => setPrefs({ language: event.target.value as Language })}
          >
            {Object.entries(languages).map(([code, name]) => (
              <option key={code} value={code}>
                {name}
              </option>
            ))}
          </Select>
          <Button id="welcome-done" variant="primary" onClick={onClose}>
            {t("welcome.done")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** The ways to hand Sayl a download. Everything here is also in Settings. */
export function Welcome() {
  const open = useUi((state) => state.intro);
  const show = useUi((state) => state.showIntro);
  const setPrefs = useUi((state) => state.setPrefs);
  useFirstRun();
  if (!open) return null;
  return (
    <Intro
      onClose={() => {
        setPrefs({ welcomed: true });
        show(false);
      }}
    />
  );
}
