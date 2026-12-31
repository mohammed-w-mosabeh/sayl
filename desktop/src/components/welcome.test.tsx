import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ApiProvider } from "@/components/providers";
import { Welcome } from "@/components/welcome";
import { makeApi } from "@/lib/api/client";
import { I18nProvider } from "@/lib/i18n";
import english from "@/lib/i18n/en.json";
import { DEFAULT_PREFS, normalizePrefs, useUi } from "@/lib/prefs";
import { download } from "@/test/fixtures";

const connection = { baseUrl: "http://127.0.0.1:1", token: "t" };
let asked: string[] = [];

function show(rows: unknown[]) {
  asked = [];
  const answers: Record<string, unknown> = {
    "GET /downloads": rows,
    "GET /settings": {},
    "PUT /settings": { clipboard_enabled: false },
    "GET /info": { clipboard: "unavailable" },
    "GET /capture": { enabled: false, health: "off" },
    "GET /phones": { phones: [], links: [], addresses: [], port: 0, problem: "" },
  };
  const api = makeApi(connection, async (input, init) => {
    const request = new Request(input, init);
    const key = `${request.method} ${new URL(request.url).pathname}`;
    asked.push(request.method === "PUT" ? `${key} ${await request.text()}` : key);
    return new Response(JSON.stringify(answers[key] ?? {}), {
      headers: { "Content-Type": "application/json" },
    });
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <I18nProvider language="en">
        <ApiProvider api={api} connection={connection}>
          <Welcome />
        </ApiProvider>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

describe("the introduction", () => {
  beforeEach(() => useUi.setState({ prefs: DEFAULT_PREFS, prefsReady: true, intro: false }));
  afterEach(cleanup);

  it("opens once for a person with no downloads, and remembers that it was closed", async () => {
    show([]);
    expect(await screen.findByText(english["welcome.title"])).toBeTruthy();
    expect(await screen.findByText(english["welcome.copy.unavailable"])).toBeTruthy();
    fireEvent.click(screen.getByText(english["welcome.done"]));
    await waitFor(() => expect(screen.queryByText(english["welcome.title"])).toBeNull());
    expect(useUi.getState().prefs.welcomed).toBe(true);
    expect(normalizePrefs(useUi.getState().prefs).welcomed).toBe(true);
  });

  it("stays away from somebody who already uses Sayl", async () => {
    show([download()]);
    await waitFor(() => expect(asked).toContain("GET /downloads"));
    await new Promise((done) => setTimeout(done, 50));
    expect(screen.queryByText(english["welcome.title"])).toBeNull();
  });

  it("waits until the daemon's copy of the preferences is known", async () => {
    useUi.setState({ prefsReady: false });
    show([]);
    await new Promise((done) => setTimeout(done, 50));
    expect(asked).toEqual([]);
    expect(screen.queryByText(english["welcome.title"])).toBeNull();
  });

  it("switches the clipboard off, and turns nothing on without asking", async () => {
    show([]);
    const clipboard = await screen.findByRole("switch");
    await waitFor(() => expect((clipboard as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(clipboard);
    await waitFor(() => expect(asked).toContain('PUT /settings {"clipboard_enabled":false}'));
    fireEvent.click(screen.getByText(english["welcome.capture.set_up"]));
    expect(await screen.findByText(english["capture.consent.title"])).toBeTruthy();
    expect(asked.filter((one) => one.startsWith("PUT /capture"))).toEqual([]);
    fireEvent.click(screen.getByText(english["action.cancel"]));
    expect(await screen.findByText(english["welcome.title"])).toBeTruthy(); // Back where they were.
  });
});
