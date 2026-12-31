import createClient from "openapi-fetch";
import type { Connection } from "./connection";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
export type Download = Schemas["DownloadOut"];
export type Probe = Schemas["ProbeOut"];
export type Info = Schemas["InfoOut"];
export type Category = Schemas["Category"];
export type AddDownload = Schemas["AddDownload"];
export type Status = Download["status"];
export type Schedule = Schemas["ScheduleOut"];
export type ScheduleIn = Schemas["ScheduleIn"];
export type QueueState = Schemas["QueueOut"];
export type Grab = Schemas["GrabOut"];
export type GrabIn = Schemas["GrabIn"];
export type BatchIn = Schemas["BatchIn"];
export type Credential = Schemas["CredentialOut"];
export type Stats = Schemas["StatsOut"];

export type Api = ReturnType<typeof makeApi>;

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/** The daemon's message for the person, never the raw body. */
function detail(error: unknown, status: number): string {
  if (error && typeof error === "object" && "detail" in error) {
    const value = (error as { detail: unknown }).detail;
    if (typeof value === "string") return value;
    if (Array.isArray(value) && value[0] && typeof value[0] === "object" && "msg" in value[0]) {
      return String((value[0] as { msg: unknown }).msg);
    }
  }
  return `sayld answered ${status}`;
}

interface Result<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

export async function unwrap<T>(call: Promise<Result<T>>): Promise<T> {
  const { data, error, response } = await call;
  if (!response.ok || error !== undefined) throw new ApiError(detail(error, response.status), response.status);
  return data as T;
}

export function makeApi(connection: Connection, fetcher: typeof fetch = globalThis.fetch) {
  const client = createClient<paths>({
    baseUrl: connection.baseUrl,
    headers: { Authorization: `Bearer ${connection.token}` },
    fetch: (request) => fetcher(request),
  });
  const id = (download: string) => ({ params: { path: { download_id: download } } });
  return {
    info: () => unwrap(client.GET("/info")),
    downloads: () => unwrap(client.GET("/downloads")),
    download: (download: string) => unwrap(client.GET("/downloads/{download_id}", id(download))),
    add: (body: AddDownload) => unwrap(client.POST("/downloads", { body })),
    probe: (url: string, headers: Record<string, string> = {}) =>
      unwrap(client.POST("/probe", { body: { url, headers } })),
    media: () => unwrap(client.GET("/capture/media")) as Promise<unknown>,
    capture: () => unwrap(client.GET("/capture")),
    /** The desktop's proxy setting follows the switch; without it nothing is captured. */
    setCapture: (enabled: boolean) =>
      unwrap(client.PUT("/capture", { body: { enabled, system_proxy: enabled } })),
    installCa: (system: boolean) =>
      unwrap(client.POST("/capture/ca", { body: { system } })) as Promise<Record<string, unknown>>,
    uninstallCapture: () =>
      unwrap(client.POST("/capture/uninstall")) as Promise<Record<string, unknown>>,
    passthrough: () => unwrap(client.GET("/capture/passthrough")),
    setPassthrough: (user: string[], off: string[]) =>
      unwrap(client.PUT("/capture/passthrough", { body: { user, off } })),
    forgetBypass: (host: string) =>
      unwrap(client.DELETE("/capture/passthrough/temporary/{host}", { params: { path: { host } } })),
    pause: (download: string) => unwrap(client.POST("/downloads/{download_id}/pause", id(download))),
    resume: (download: string) =>
      unwrap(client.POST("/downloads/{download_id}/resume", id(download))),
    remove: (download: string) => unwrap(client.DELETE("/downloads/{download_id}", id(download))),
    patch: (download: string, body: Schemas["PatchDownload"]) =>
      unwrap(client.PATCH("/downloads/{download_id}", { ...id(download), body })),
    refresh: (download: string, url: string) =>
      unwrap(
        client.POST("/downloads/{download_id}/refresh-url", {
          ...id(download),
          body: { url, headers: {} },
        }),
      ),
    settings: () => unwrap(client.GET("/settings")) as Promise<Record<string, unknown>>,
    putSettings: (values: Record<string, unknown>) =>
      unwrap(client.PUT("/settings", { body: values })) as Promise<Record<string, unknown>>,
    categories: () => unwrap(client.GET("/categories")),
    addCategory: (body: Category) => unwrap(client.POST("/categories", { body })),
    removeCategory: (key: string) =>
      unwrap(client.DELETE("/categories/{key}", { params: { path: { key } } })),
    replaceCategory: (key: string, body: Category) =>
      unwrap(client.PUT("/categories/{key}", { params: { path: { key } }, body })),
    schedules: () => unwrap(client.GET("/schedules")),
    addSchedule: (body: ScheduleIn) => unwrap(client.POST("/schedules", { body })),
    replaceSchedule: (key: string, body: ScheduleIn) =>
      unwrap(client.PUT("/schedules/{key}", { params: { path: { key } }, body })),
    removeSchedule: (key: string) =>
      unwrap(client.DELETE("/schedules/{key}", { params: { path: { key } } })),
    runSchedule: (key: string) =>
      unwrap(client.POST("/schedules/{key}/run", { params: { path: { key } } })),
    queue: () => unwrap(client.GET("/queue")),
    startQueue: () => unwrap(client.POST("/queue/start")),
    stopQueue: () => unwrap(client.POST("/queue/stop")),
    cancelPostAction: () => unwrap(client.POST("/queue/post-action/cancel")),
    verify: (download: string, checksum = "") =>
      unwrap(client.POST("/downloads/{download_id}/verify", { ...id(download), body: { checksum } })),
    batch: (body: BatchIn) => unwrap(client.POST("/batch", { body })),
    grab: (body: GrabIn) => unwrap(client.POST("/grab-site", { body })),
    grabStatus: (grab: string) =>
      unwrap(client.GET("/grab-site/{grab_id}", { params: { path: { grab_id: grab } } })),
    cancelGrab: (grab: string) =>
      unwrap(client.DELETE("/grab-site/{grab_id}", { params: { path: { grab_id: grab } } })),
    browsers: () => unwrap(client.GET("/browsers")),
    credentials: () => unwrap(client.GET("/credentials")),
    putCredential: (host: string, username: string, password: string) =>
      unwrap(
        client.PUT("/credentials/{host}", { params: { path: { host } }, body: { username, password } }),
      ),
    removeCredential: (host: string) =>
      unwrap(client.DELETE("/credentials/{host}", { params: { path: { host } } })),
    exportSettings: () =>
      unwrap(client.GET("/settings/export")) as Promise<Record<string, unknown>>,
    saveSettings: (path: string) => unwrap(client.POST("/settings/save", { body: { path } })),
    importSettings: (document: Record<string, unknown>) =>
      unwrap(client.POST("/settings/import", { body: document })),
    exportHistory: () =>
      unwrap(client.GET("/history/export")) as Promise<Record<string, unknown>>,
    saveHistory: (path: string) => unwrap(client.POST("/history/save", { body: { path } })),
    importHistory: (document: Record<string, unknown>) =>
      unwrap(client.POST("/history/import", { body: document })),
    stats: () => unwrap(client.GET("/stats")),
    ytdlpUpdate: () => unwrap(client.POST("/ytdlp/update")),
    sources: () => unwrap(client.GET("/sources")),
    putSources: (body: Partial<Schemas["SourcesIn"]>) =>
      unwrap(client.PUT("/sources", { body: { rules: {}, ...body } })),
    resetSource: (key: string) =>
      unwrap(client.POST("/sources/{key}/reset", { params: { path: { key } } })),
    phones: () => unwrap(client.GET("/phones")),
    startPairing: () => unwrap(client.POST("/phones/pairing")),
    stopPairing: () => unwrap(client.DELETE("/phones/pairing")),
    changePhone: (key: string, body: Schemas["PhoneIn"]) =>
      unwrap(client.PATCH("/phones/{key}", { params: { path: { key } }, body })),
    forgetPhone: (key: string) =>
      unwrap(client.DELETE("/phones/{key}", { params: { path: { key } } })),
    acceptLinks: (ids: string[]) => unwrap(client.POST("/phones/links/accept", { body: { ids } })),
    dismissLink: (link: string) =>
      unwrap(client.DELETE("/phones/links/{link_id}", { params: { path: { link_id: link } } })),
    guests: () => unwrap(client.GET("/guests")),
    inviteGuests: (quota: number) => unwrap(client.POST("/guests", { body: { quota } })),
    stopGuests: () => unwrap(client.DELETE("/guests")),
    changeGuest: (key: string, quota: number) =>
      unwrap(client.PATCH("/guests/{key}", { params: { path: { key } }, body: { quota } })),
    kickGuest: (key: string) => unwrap(client.DELETE("/guests/{key}", { params: { path: { key } } })),
    tokens: () => unwrap(client.GET("/tokens")),
    createToken: (body: Schemas["TokenIn"]) => unwrap(client.POST("/tokens", { body })),
    revokeToken: (key: string) => unwrap(client.DELETE("/tokens/{key}", { params: { path: { key } } })),
    power: () => unwrap(client.GET("/power")),
    putPower: (body: Schemas["Timetable"]) => unwrap(client.PUT("/power", { body })),
    importCuts: (text: string) => unwrap(client.POST("/power/import", { body: { text, replace: false } })),
    downloadAnyway: (on: boolean) => unwrap(client.POST("/power/anyway", { body: { on } })),
    removePowerProvider: (name: string) =>
      unwrap(client.DELETE("/power/providers/{name}", { params: { path: { name } } })),
    after: () => unwrap(client.GET("/after")),
    putAfter: (body: Schemas["Options"]) => unwrap(client.PUT("/after", { body })),
    /** Without rules: the saved ones. */
    previewRules: (rules?: Schemas["Rule"][]) =>
      unwrap(client.POST("/after/preview", { body: { rules: rules ?? null } })),
    sortNow: (ids: string[]) => unwrap(client.POST("/after/sort", { body: { ids } })),
    journal: () => unwrap(client.GET("/after/journal")),
    undo: (key: number) => unwrap(client.POST("/after/journal/{key}/undo", { params: { path: { key } } })),
    unpack: (download: string) => unwrap(client.POST("/downloads/{download_id}/extract", id(download))),
    diagnostics: () => unwrap(client.GET("/diagnostics")),
    repairDiagnostics: () => unwrap(client.POST("/diagnostics/repair")),
  };
}
