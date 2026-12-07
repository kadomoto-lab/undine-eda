// @vitest-environment jsdom
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "./api";
import { setLocale } from "./i18n";
import { App } from "./App";

// The project selector marks a project whose project.json names it otherwise than its folder (a copy or a clone keeps
// the original's name): the option is the folder's (what the URLs use), with the server's message as its title.
vi.mock("./editors/SchematicView", () => ({ SchematicView: () => null }));
vi.mock("./editors/LayoutEditor", () => ({ LayoutEditor: () => null }));
vi.mock("./editors/CellOverview", () => ({ CellOverview: () => null }));
vi.mock("./layout", () => ({ Splitter: () => null, RowSplitter: () => null, TabStrip: ({ children }: { children: React.ReactNode }) => children }));
vi.mock("./panels/ChatPanel", () => ({ ChatPanel: () => null }));
vi.mock("./panels/ChangesPanel", () => ({ ChangesPanel: () => null }));
const WHY = vi.hoisted(() => "project my_soc: project.json names it 'sky130_soc', not 'my_soc' (its folder, which Undine finds it by; a copy or a clone keeps the original's name): run `undine fix-name my_soc` to set the name to the folder's, or rename the folder to sky130_soc");
vi.mock("./api", async (original) => ({ ...await original<typeof import("./api")>(), api: {
  projects: vi.fn(async () => [{ name: "p", pdk: null, pdk_requested: null }, { name: "my_soc", pdk: null, pdk_requested: null,
    name_mismatch: { folder: "my_soc", name: "sky130_soc", fix: "undine fix-name my_soc", message: WHY } }]),
  pdks: vi.fn(async () => []),
  project: vi.fn(),
  cells: vi.fn(async () => []),
  changesets: vi.fn(async () => []), live: vi.fn(async () => []),
  activity: vi.fn(async () => ({ records: [], last: 0, writer: null })),
  deps: vi.fn(),
  depsSync: vi.fn(), depsLock: vi.fn(),
  rescanPdks: vi.fn(),
  pdkFetchPlan: vi.fn(async () => new Promise(() => {})),
  confirmPdkFetch: vi.fn(),
  gitStatus: vi.fn(async () => ({ repo: false, setup: null, prefix: null, branch: null, head: null, operation: null, conflicted: [], cells: [], other: [], unsaved: [] })),
  gitLog: vi.fn(async () => ({ commits: [], more: false })),
} }));
const mocked = api as unknown as Record<keyof typeof api, ReturnType<typeof vi.fn>>;

beforeEach(async () => {
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => storage.set(key, value) });
  await setLocale("en");
  mocked.project.mockResolvedValue({ name: "p", pdk: null, pdk_requested: null, libraries: [] });
  mocked.deps.mockResolvedValue({ format: 1, libraries: [], tools: [], issues: [], warnings: [], notes: [], ok: true,
    pdk: { requested: null, locked: null, commit: null, installed: null, state: "none", changed: [], verified_by: null, ok: true } });
  location.hash = "#/p/p";
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); location.hash = ""; });

it("marks a project whose project.json names it otherwise than its folder, with the message and the fix", async () => {
  render(<App />);
  await act(async () => {}); await act(async () => {});
  const options = [...document.querySelectorAll(".projsel option")] as HTMLOptionElement[];
  const odd = options.find((o) => o.value === "my_soc");
  expect(odd?.textContent).toBe("my_soc ⚠");              // by its folder: the URL that opens it
  expect(odd?.title).toBe(WHY);
  expect(odd?.title).toContain("`undine fix-name my_soc`");
  const plain = options.find((o) => o.value === "p");
  expect(plain?.textContent).toBe("p");
  expect(plain?.title).toBe("");
});
