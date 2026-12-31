"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, KeyRound } from "lucide-react";
import { useState } from "react";
import { useApi } from "@/components/providers";
import { Section } from "@/components/section";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/input";
import type { Schemas } from "@/lib/api/client";
import { TOKENS } from "@/lib/events";
import { dateTime } from "@/lib/format";
import { useI18n } from "@/lib/i18n";

type Token = Schemas["TokenOut"];
const SCOPES = ["read", "control"] as const;

function Row({ token }: { token: Token }) {
  const i18n = useI18n();
  const { t } = i18n;
  const api = useApi();
  const client = useQueryClient();
  const [asking, setAsking] = useState(false);
  const revoke = useMutation({
    mutationFn: () => api.revokeToken(token.id),
    onSettled: () => client.invalidateQueries({ queryKey: TOKENS }),
  });
  return (
    <li className="flex flex-wrap items-center gap-3 px-3 py-2 text-sm" data-token={token.name}>
      <div className="grid min-w-0 flex-1 gap-0.5">
        <span className="truncate font-medium">
          <bdi>{token.name}</bdi>
        </span>
        <span className="text-xs text-muted-foreground">
          {t(`tokens.scope.${token.scope}`)}
          {" · "}
          {token.last_used
            ? t("tokens.last_used", { time: dateTime(i18n, token.last_used) })
            : t("tokens.never_used")}
        </span>
        {revoke.error ? <span className="text-xs text-danger">{revoke.error.message}</span> : null}
      </div>
      {asking ? (
        <>
          <Button size="sm" onClick={() => setAsking(false)}>
            {t("action.cancel")}
          </Button>
          <Button
            size="sm"
            variant="danger"
            data-action="confirm-revoke"
            disabled={revoke.isPending}
            onClick={() => revoke.mutate()}
          >
            {t("tokens.revoke.confirm")}
          </Button>
        </>
      ) : (
        <Button size="sm" data-action="revoke" onClick={() => setAsking(true)}>
          {t("tokens.revoke")}
        </Button>
      )}
    </li>
  );
}

/** The one time a token can be seen. */
function Fresh({ name, token, onDone }: { name: string; token: string; onDone: () => void }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  return (
    <div role="status" className="grid gap-2 rounded-md border border-primary bg-accent p-4 text-sm">
      <p className="font-medium">{t("tokens.fresh", { name })}</p>
      <div className="flex items-center gap-2">
        <code id="token-value" dir="ltr" className="min-w-0 flex-1 rounded-md border bg-card px-3 py-2 break-all select-all">
          {token}
        </code>
        <Button
          size="icon"
          aria-label={copied ? t("action.copied") : t("tokens.copy")}
          title={copied ? t("action.copied") : t("tokens.copy")}
          onClick={() => void navigator.clipboard.writeText(token).then(() => setCopied(true))}
        >
          {copied ? <Check /> : <Copy />}
        </Button>
      </div>
      <div>
        <Button id="token-done" size="sm" onClick={onDone}>
          {t("tokens.done")}
        </Button>
      </div>
    </div>
  );
}

export function TokensSection() {
  const { t } = useI18n();
  const api = useApi();
  const client = useQueryClient();
  const tokens = useQuery({ queryKey: TOKENS, queryFn: api.tokens });
  const [name, setName] = useState("");
  const [scope, setScope] = useState<Token["scope"]>("read");
  const [fresh, setFresh] = useState<{ name: string; token: string } | null>(null);
  const create = useMutation({
    mutationFn: () => api.createToken({ name: name.trim(), scope }),
    onSuccess: (made) => {
      setFresh({ name: made.name, token: made.token }); // Not in the query cache.
      setName("");
      setScope("read");
      create.reset();
    },
    onSettled: () => client.invalidateQueries({ queryKey: TOKENS }),
  });

  return (
    <Section title={t("tokens.title")} body={t("tokens.body")}>
      {tokens.data?.length ? (
        <ul className="divide-y rounded-md border">
          {tokens.data.map((token) => (
            <Row key={token.id} token={token} />
          ))}
        </ul>
      ) : null}
      {tokens.error ? <p className="text-sm text-danger">{tokens.error.message}</p> : null}
      {fresh ? <Fresh {...fresh} onDone={() => setFresh(null)} /> : null}
      <form
        className="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end"
        onSubmit={(event) => {
          event.preventDefault();
          if (name.trim()) create.mutate();
        }}
      >
        <Field label={t("tokens.name")} htmlFor="token-name">
          <Input
            id="token-name"
            dir="auto"
            maxLength={60}
            placeholder="Hearth"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </Field>
        <Field label={t("tokens.scope")} htmlFor="token-scope">
          <Select
            id="token-scope"
            value={scope}
            onChange={(event) => setScope(event.target.value as Token["scope"])}
          >
            {SCOPES.map((one) => (
              <option key={one} value={one}>
                {t(`tokens.scope.${one}`)}
              </option>
            ))}
          </Select>
        </Field>
        <Button id="token-create" type="submit" disabled={!name.trim() || create.isPending}>
          <KeyRound />
          {t("tokens.create")}
        </Button>
      </form>
      {create.error ? (
        <p role="alert" className="text-sm text-danger">
          {create.error.message}
        </p>
      ) : null}
    </Section>
  );
}
