// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type JobStatus } from "../api";
import { setLocale, t } from "../i18n";
import { LibreLanePanel } from "./LibreLanePanel";

vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), api: {
  jobs: vi.fn(), jobFreshness: vi.fn(), flows: vi.fn(), checkFlow: vi.fn(), librelaneResult: vi.fn(), importGds: vi.fn(),
} }));

const toast = vi.fn();
const onImported = vi.fn();
const run: JobStatus = { id: "run2", kind: "librelane", title: "LibreLane", cell: "core", lib: "l", state: "done",
  summary: { metrics: {}, gds: "final/gds/core.gds", errors: [] } } as JobStatus;
beforeEach(async () => {
  vi.resetAllMocks();
  vi.mocked(api.jobs).mockResolvedValue([run]);
  vi.mocked(api.jobFreshness).mockResolvedValue({ fresh: true, changed: [] });
  vi.mocked(api.flows).mockResolvedValue({ flows: [{ name: "core", target: "librelane", top: { lib: "l", cell: "core" },
    clock: { port: "none" }, floorplan: { core_util: 40 }, variables: {} }], librelane: { available: true, command: "librelane" } } as never);
  vi.mocked(api.checkFlow).mockResolvedValue({ missing: [], derived: [], ignored: [] } as never);
  vi.mocked(api.librelaneResult).mockResolvedValue({ run: "r", gds: "final/gds/core.gds", derived: [], log: "" });
  await setLocale("en");
});
afterEach(() => { cleanup(); });
async function open() {
  render(<LibreLanePanel project="p" lib="l" cell="core" ports={[]} onOpenIntent={() => {}} onImported={onImported} toast={toast} />);
  await act(async () => {});
}

describe("importing a run's GDS", () => {
  it("asks to replace the cells an earlier run left with other content, and sends replace only when told to", async () => {
    vi.mocked(api.importGds)
      .mockRejectedValueOnce(new ApiError(409, "l: cells with other content", "cell_clash", { cells: ["core", "core_sub"] }))
      .mockResolvedValueOnce({ new_cells: [], top: "core" });
    await open();
    await act(async () => { fireEvent.click(screen.getByText(t("librelane:importGds"))); });
    expect(api.importGds).toHaveBeenLastCalledWith("p", "run2", undefined);
    expect(screen.getByText(t("librelane:clash", { lib: "l", cells: "core, core_sub" }))).toBeTruthy();
    expect(toast).not.toHaveBeenCalled();
    expect(onImported).not.toHaveBeenCalled();
    await act(async () => { fireEvent.click(screen.getByText(t("librelane:replace"))); });
    expect(api.importGds).toHaveBeenLastCalledWith("p", "run2", ["core", "core_sub"]);
    expect(onImported).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(t("librelane:replace"))).toBeNull();
  });

  it("cancelling the replace imports nothing, and another error is a toast", async () => {
    vi.mocked(api.importGds)
      .mockRejectedValueOnce(new ApiError(409, "clash", "cell_clash", { cells: ["core"] }))
      .mockRejectedValueOnce(new ApiError(400, "library is read-only"));
    await open();
    await act(async () => { fireEvent.click(screen.getByText(t("librelane:importGds"))); });
    await act(async () => { fireEvent.click(screen.getByText(t("librelane:cancel"))); });
    expect(screen.queryByText(t("librelane:replace"))).toBeNull();
    expect(api.importGds).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(screen.getByText(t("librelane:importGds"))); });
    expect(toast).toHaveBeenCalledWith(expect.anything(), "error");
    expect(screen.queryByText(t("librelane:replace"))).toBeNull();
    expect(onImported).not.toHaveBeenCalled();
  });
});
