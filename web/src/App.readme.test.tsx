// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setLocale, t } from "./i18n";
import { App, hashOpen } from "./App";

// A library's README.md is the first row of the expanded library (Add README for a writable one without it), hidden
// while a cell search is on; it opens a README tab.
const shown = vi.hoisted(() => [] as { lib: string; readonly: boolean }[]);
vi.mock("./editors/ReadmeView", () => ({ README: "README.md",
  ReadmeView: (p: { lib: string; readonly: boolean }) => { shown.push(p); return <div data-testid="readmeview">{p.lib}</div>; } }));
vi.mock("./editors/LayoutEditor", () => ({ LayoutEditor: () => null }));
vi.mock("./editors/SchematicView", () => ({ SchematicView: () => null }));
vi.mock("./editors/CellOverview", () => ({ CellOverview: () => null }));
vi.mock("./layout", () => ({ Splitter: () => null, RowSplitter: () => null, TabStrip: ({ children }: { children: React.ReactNode }) => children }));
vi.mock("./panels/ChatPanel", () => ({ ChatPanel: () => null }));
vi.mock("./panels/ChangesPanel", () => ({ ChangesPanel: () => null }));
vi.mock("./api", async (original) => ({ ...await original<typeof import("./api")>(), api: {
  projects: vi.fn(async () => [{ name: "p", pdk: null, pdk_requested: null }]),
  pdks: vi.fn(async () => []),
  project: vi.fn(async () => ({ name: "p", pdk: null, pdk_requested: null, libraries: [
    { name: "ip", readonly: false, origin: "project", has_layout: false, readme: true },
    { name: "fresh", readonly: false, origin: "project", has_layout: false, readme: false },
    { name: "dep", readonly: true, origin: "dep", has_layout: false, readme: false },
  ] })),
  cells: vi.fn(async () => [{ name: "inv", views: ["rtl"], top: false }, { name: "buf", views: ["rtl"], top: false }]),
  changesets: vi.fn(async () => []), live: vi.fn(async () => []),
  deps: vi.fn(async () => ({ format: 1, libraries: [], tools: [], issues: [], warnings: [], notes: [], ok: true,
    pdk: { requested: null, locked: null, commit: null, installed: null, state: "none", changed: [], verified_by: null, ok: true } })),
  gitStatus: vi.fn(async () => ({ repo: false, setup: null, prefix: null, branch: null, head: null, operation: null, conflicted: [], cells: [], other: [], unsaved: [] })),
  gitLog: vi.fn(async () => ({ commits: [], more: false })),
} }));

beforeEach(async () => {
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem: (k: string) => storage.get(k) ?? null, setItem: (k: string, v: string) => storage.set(k, v) });
  await setLocale("en");
  shown.length = 0;
  location.hash = "#/p/p";
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); location.hash = ""; });
const settle = async () => { await act(async () => {}); await act(async () => {}); };
const rowsOf = (lib: string) => {
  const row = [...document.querySelectorAll(".librow")].find((r) => r.querySelector(".libname")?.textContent === lib)!;
  return [...row.nextElementSibling!.querySelectorAll(".cellrow")].map((r) => r.querySelector(".cellname")!.textContent);
};
const libRow = (lib: string) => [...document.querySelectorAll(".librow")].find((r) => r.querySelector(".libname")?.textContent === lib)!;

it("lists README.md first, opens it in a tab, and hides it during a search", async () => {
  render(<App />);
  await settle();
  expect(rowsOf("ip")).toEqual(["README.md", "inv", "buf"]);

  fireEvent.click(screen.getByText("README.md"));
  await settle();
  expect(screen.getByTestId("readmeview").textContent).toBe("ip");
  expect(shown[shown.length - 1].readonly).toBe(false);
  expect(document.querySelector(".tab.on")!.textContent).toContain("ip/README.md");

  fireEvent.change(screen.getByPlaceholderText(t("app:cell.find")), { target: { value: "inv" } });
  await settle();
  expect(rowsOf("ip")).toEqual(["inv"]);
});

it("offers Add README in a writable library without one, nothing in a read-only one", async () => {
  render(<App />);
  await settle();
  fireEvent.click(libRow("fresh"));
  fireEvent.click(libRow("dep"));
  await settle();
  expect(rowsOf("fresh")).toEqual([t("readme:add"), "inv", "buf"]);
  expect(rowsOf("dep")).toEqual(["inv", "buf"]);
  fireEvent.click(screen.getByText(t("readme:add")));
  await settle();
  expect(screen.getByTestId("readmeview").textContent).toBe("fresh");
});

it("opens a README from a deep link", () => {
  location.hash = "#/p/p/o/ip/readme";
  expect(hashOpen()).toEqual({ lib: "ip", cell: "", view: "readme" });
  location.hash = "#/p/p/o/ip/readme/rtl";
  expect(hashOpen()).toEqual({ lib: "ip", cell: "readme", view: "rtl" });
});
