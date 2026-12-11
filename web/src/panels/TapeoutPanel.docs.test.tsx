// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import { setLocale, t } from "../i18n";
import { TapeoutPanel } from "./TapeoutPanel";

// The Tiny Tapeout target's `docs` param (the export's docs/info.md from a Markdown file of the project) is the
// Datasheet field: labelled in each language, and what is typed in goes to the checks and the export as params.docs.
vi.mock("../App", () => ({ hashParam: () => null }));
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), api: {
  jobs: vi.fn(), tapeoutTargets: vi.fn(), tapeoutCheck: vi.fn(), signoff: vi.fn(), tapeoutSuite: vi.fn(), tapeoutExport: vi.fn(),
} }));
const mocked = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const settle = async () => { for (let i = 0; i < 3; i++) await act(async () => {}); };

beforeEach(() => {
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem: (k: string) => storage.get(k) ?? null, setItem: (k: string, v: string) => storage.set(k, v) });
  for (const f of Object.values(mocked)) f.mockReset();
  mocked.jobs.mockResolvedValue([]);
  mocked.tapeoutTargets.mockResolvedValue([{ id: "tt-sky130-analog", label: "TT", family: "sky130", note: "",
    params: { top_module: "", title: "", docs: "", tiles: "1x2" } }]);
  mocked.tapeoutCheck.mockResolvedValue({ checks: [] });
  mocked.signoff.mockResolvedValue({ checks: [] });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("TapeoutPanel's Datasheet field", () => {
  for (const lang of ["en", "ja"] as const) {
    it(`is labelled in ${lang} and sends docs with the checks`, async () => {
      await setLocale(lang);
      render(<TapeoutPanel project="p" lib="soc_tt_sar" cell="tt_sar8" version={0} toast={vi.fn()} />);
      await settle();
      const label = t("verification:tapeout.docs");
      expect(label).not.toBe("tapeout.docs");
      expect(label).toContain("docs/info.md");
      const span = screen.getByText(label);
      const input = span.parentElement!.querySelector("input")!;
      fireEvent.change(input, { target: { value: "libs/soc_tt_sar/info.md" } });
      fireEvent.blur(input);
      await settle();
      const last = mocked.tapeoutCheck.mock.calls.at(-1)!;
      expect(last.slice(0, 4)).toEqual(["p", "soc_tt_sar", "tt_sar8", "tt-sky130-analog"]);
      expect(last[4]).toMatchObject({ docs: "libs/soc_tt_sar/info.md", top_module: "tt_um_tt_sar8" });
    });
  }
});
