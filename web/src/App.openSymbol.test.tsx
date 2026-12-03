// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "./api";
import { setLocale } from "./i18n";
import { App } from "./App";

// A schematic's instance names its symbol by a reference: a cell's is its folder path, lib/cell/cell.sym (cellpath.ts).
const state = vi.hoisted(() => ({ mounts: {} as Record<string, number>, ref: "" }));
type EditorProps = { lib: string; cell: string; onOpenSymbol?: (symbol: string) => void };
vi.mock("./editors/SchematicView", async () => {
  const { useEffect } = await import("react");
  return { SchematicView: ({ lib, cell, onOpenSymbol }: EditorProps) => {
    const key = `${lib}/${cell}/schematic`;
    useEffect(() => { state.mounts[key] = (state.mounts[key] ?? 0) + 1; }, []);
    return <button data-testid={key} onClick={() => onOpenSymbol?.(state.ref)}>open</button>;
  } };
});
vi.mock("./editors/SymbolEditor", async () => {
  const { useEffect } = await import("react");
  return { SymbolEditor: ({ lib, cell }: EditorProps) => {
    const key = `${lib}/${cell}/symbol`;
    useEffect(() => { state.mounts[key] = (state.mounts[key] ?? 0) + 1; }, []);
    return null;
  } };
});
vi.mock("./layout", () => ({ Splitter: () => null, RowSplitter: () => null, TabStrip: ({ children }: { children: React.ReactNode }) => children }));
vi.mock("./editors/LayoutEditor", () => ({ LayoutEditor: () => null }));
vi.mock("./panels/ChatPanel", () => ({ ChatPanel: () => null }));
vi.mock("./panels/ChangesPanel", () => ({ ChangesPanel: () => null }));
vi.mock("./panels/SymbolCheckPanel", () => ({ SymbolCheckPanel: () => null }));
vi.mock("./api", async (original) => ({ ...await original<typeof import("./api")>(), api: {
  projects: vi.fn(async () => [{ name: "p", pdk: null, pdk_requested: null }]),
  pdks: vi.fn(async () => []),
  project: vi.fn(async () => ({ name: "p", pdk: null, pdk_requested: null, libraries: [
    { name: "l", readonly: false, origin: "project", has_layout: false }, { name: "ip", readonly: true, origin: "project", has_layout: false },
  ] })),
  cells: vi.fn(async (_p: string, lib: string) => lib === "ip"
    ? [{ name: "amp", views: ["symbol", "schematic"], top: false }, { name: "a b", views: ["symbol"], top: false }]
    : [{ name: "top", views: ["schematic"], top: true }, { name: "amp", views: ["symbol", "schematic"], top: false }]),
  changesets: vi.fn(async () => []), live: vi.fn(async () => []),
  deps: vi.fn(async () => ({ format: 1, libraries: [], tools: [], issues: [], warnings: [], notes: [], ok: true,
    pdk: { requested: null, locked: null, commit: null, installed: null, state: "none", changed: [], verified_by: null, ok: true } })),
  gitStatus: vi.fn(async () => ({ repo: false, setup: null, prefix: null, branch: null, head: null, operation: null, conflicted: [], cells: [], other: [], unsaved: [] })),
} }));

beforeEach(async () => {
  vi.clearAllMocks();
  state.mounts = {};
  location.hash = "#/p/p?chat=0";
  const tabs = [{ id: "l/top/schematic", lib: "l", cell: "top", view: "schematic" }];
  const storage = new Map([["undine.tabs.p", JSON.stringify({ tabs, active: "l/top/schematic" })]]);
  vi.stubGlobal("localStorage", { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => storage.set(key, value) });
  await setLocale("en");
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const openRef = async (ref: string) => {
  render(<App />); await act(async () => {});
  state.ref = ref;
  await act(async () => fireEvent.click(screen.getByTestId("l/top/schematic")));
  await act(async () => {});
};

it("opens the cell of a library-qualified folder reference in that library", async () => {
  await openRef("ip/amp/amp.sym");
  expect(state.mounts["ip/amp/schematic"]).toBe(1);
  expect(state.mounts["l/amp/schematic"]).toBeUndefined();
});

it("opens a %-encoded cell folder by its cell name", async () => {
  await openRef("ip/a%20b/a%20b.sym");
  expect(state.mounts["ip/a b/symbol"]).toBe(1);
});

it("looks a folder reference relative to the placing library up there first", async () => {
  await openRef("amp/amp.sym");
  expect(state.mounts["l/amp/schematic"]).toBe(1);
  expect(state.mounts["ip/amp/schematic"]).toBeUndefined();
});

it("does not read lib/cell/cell.sym as the flat lib/cell.sym of a library named after the cell", async () => {
  await openRef("nolib/amp/amp.sym");                              // a library the project does not have
  expect(state.mounts["l/amp/schematic"]).toBeUndefined();
  expect(state.mounts["ip/amp/schematic"]).toBeUndefined();
  expect(api.cells).not.toHaveBeenCalledWith("p", "amp");
});
