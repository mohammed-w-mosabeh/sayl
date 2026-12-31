"use client";

import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import type { Download } from "@/lib/api/client";
import { CAPTURE, PASSTHROUGH } from "@/lib/capture";
import { socketUrl, type Connection } from "@/lib/api/connection";
import { AFTER, isAfterEvent, JOURNAL } from "@/lib/after";
import { isPhoneEvent, PHONES } from "@/lib/phones";
import { GUESTS } from "@/lib/guests";
import { isPowerEvent, POWER } from "@/lib/power";
import { SOURCES } from "@/lib/sources";
import type { Key } from "@/lib/i18n";
import { useUi } from "@/lib/prefs";

export interface DaemonEvent {
  event: string;
  id?: string;
  [field: string]: unknown;
}

export const DOWNLOADS = ["downloads"] as const;
export const TOKENS = ["tokens"] as const;
export const MEDIA = ["capture", "media"] as const;
export const QUEUE = ["queue"] as const;
export const SCHEDULES = ["schedules"] as const;

/** A video sayl-capture saw on a page, for the floating bar; not a captured download. */
export function isMediaReport(event: DaemonEvent): boolean {
  return event.event === "capture.detected" && event.kind !== "download";
}

/** Capture's switch, health, and settings: they never change the downloads list either. */
export function isStateEvent(event: DaemonEvent): boolean {
  return event.event === "capture.state" || event.event === "settings.updated";
}

/** The connections' live numbers, once a second while several are at work. */
export function isSourcesEvent(event: DaemonEvent): boolean {
  return event.event === "sources.updated";
}

/** The title of an event's desktop notification, or undefined when it is not worth one. */
export function notice(event: DaemonEvent): Key | undefined {
  if (event.event === "download.verified") return event.ok === false ? "notify.checksum_bad" : undefined;
  return NOTIFY[event.event];
}

const NOTIFY: Record<string, Key> = {
  "download.completed": "notify.completed",
  "download.failed": "notify.failed",
  "download.needs_refresh": "notify.needs_refresh",
  "download.quality_degraded": "notify.quality_degraded",
  "capture.detected": "notify.captured",
  "after.failed": "notify.after_failed",
};

const num = (value: unknown, fallback: number) => (typeof value === "number" ? value : fallback);

/**
 * Apply an event to the cached list. Progress arrives several times a second, so it is patched
 * in place; anything else changes more than the event carries, and the list is fetched again.
 */
/** Events about the queue, schedules, and site grabs: they never change the downloads list. */
export function isQueueEvent(event: DaemonEvent): boolean {
  return /^(queue|schedule|schedules|grab)\./.test(event.event);
}

export function applyEvent(
  list: Download[] | undefined,
  event: DaemonEvent,
): { list: Download[] | undefined; refetch: boolean } {
  if (
    isMediaReport(event) ||
    isQueueEvent(event) ||
    isStateEvent(event) ||
    isSourcesEvent(event) ||
    isPhoneEvent(event) ||
    isAfterEvent(event) ||
    isPowerEvent(event)
  ) {
    return { list, refetch: false };
  }
  if (!list) return { list, refetch: true };
  if (event.event === "download.progress") {
    const index = list.findIndex((row) => row.id === event.id);
    if (index < 0) return { list, refetch: true };
    const next = [...list];
    const row = list[index] as Download;
    next[index] = {
      ...row,
      status: row.status === "queued" || row.status === "probing" ? "active" : row.status,
      done_bytes: num(event.done, row.done_bytes),
      total_bytes: num(event.total, row.total_bytes),
      speed: num(event.speed, row.speed),
      connections: num(event.connections, row.connections),
    };
    return { list: next, refetch: false };
  }
  if (event.event === "download.removed") {
    return { list: list.filter((row) => row.id !== event.id), refetch: false };
  }
  return { list, refetch: true };
}

export function parseEvent(raw: unknown): DaemonEvent | null {
  if (typeof raw !== "string") return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (value && typeof value === "object" && typeof (value as DaemonEvent).event === "string") {
      return value as DaemonEvent;
    }
  } catch {
    // Not an event.
  }
  return null;
}

export function backoff(attempt: number): number {
  return Math.min(10_000, 500 * 2 ** attempt);
}

function handle(client: QueryClient, event: DaemonEvent, refetch: () => void): void {
  const { list, refetch: needed } = applyEvent(client.getQueryData<Download[]>(DOWNLOADS), event);
  if (list) client.setQueryData(DOWNLOADS, list);
  if (event.id) void client.invalidateQueries({ queryKey: ["download", event.id] });
  if (isMediaReport(event)) void client.invalidateQueries({ queryKey: MEDIA });
  if (event.event === "tokens.updated") void client.invalidateQueries({ queryKey: TOKENS });
  if (event.event === "guest.updated") void client.invalidateQueries({ queryKey: GUESTS });
  if (isPowerEvent(event)) void client.invalidateQueries({ queryKey: POWER });
  if (isAfterEvent(event)) {
    void client.invalidateQueries({ queryKey: AFTER });
    void client.invalidateQueries({ queryKey: JOURNAL });
  }
  if (isPhoneEvent(event)) void client.invalidateQueries({ queryKey: PHONES });
  if (isSourcesEvent(event)) {
    const state: Record<string, unknown> = { ...event };
    delete state.event;
    client.setQueryData(SOURCES, state);
  }
  if (isStateEvent(event)) {
    void client.invalidateQueries({ queryKey: CAPTURE });
    void client.invalidateQueries({ queryKey: PASSTHROUGH });
  }
  if (isQueueEvent(event)) {
    void client.invalidateQueries({ queryKey: QUEUE });
    void client.invalidateQueries({ queryKey: SCHEDULES });
    if (event.event === "grab.updated") void client.invalidateQueries({ queryKey: ["grab", event.id] });
  }
  if (event.event === "download.removed" && useUi.getState().selected === event.id) {
    useUi.getState().select(null);
  }
  if (needed) refetch();
}

/**
 * Follow the daemon's WebSocket for as long as the app is open, reconnecting with backoff.
 * `onEvent` sees every event after the cache is updated.
 */
export function useDaemonEvents(
  connection: Connection | null,
  onEvent?: (event: DaemonEvent) => void,
): void {
  const client = useQueryClient();
  const setLive = useUi((state) => state.setLive);

  useEffect(() => {
    if (!connection) return;
    let socket: WebSocket | null = null;
    let attempt = 0;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let pending: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;

    const refetch = () => {
      if (pending) return;
      pending = setTimeout(() => {
        pending = undefined;
        void client.invalidateQueries({ queryKey: DOWNLOADS });
      }, 250);
    };

    const open = () => {
      socket = new WebSocket(socketUrl(connection), [`bearer.${connection.token}`]);
      socket.onopen = () => {
        attempt = 0;
        setLive(true);
        refetch(); // Anything that changed while disconnected.
        void client.invalidateQueries({ queryKey: PHONES });
      };
      socket.onmessage = (message) => {
        const event = parseEvent(message.data);
        if (!event) return;
        handle(client, event, refetch);
        onEvent?.(event);
      };
      socket.onclose = () => {
        setLive(false);
        if (stopped) return;
        retry = setTimeout(open, backoff(attempt));
        attempt += 1;
      };
    };

    open();
    return () => {
      stopped = true;
      clearTimeout(retry);
      clearTimeout(pending);
      socket?.close();
      setLive(false);
    };
  }, [client, connection, onEvent, setLive]);
}
