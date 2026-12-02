// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError } from "../api";
import { setLocale, t } from "../i18n";
import { ReadmeView } from "./ReadmeView";

vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), api: { readme: vi.fn(), readmeSave: vi.fn(), readmeStep: vi.fn() } }));
const mocked = api as unknown as Record<"readme" | "readmeSave" | "readmeStep", ReturnType<typeof vi.fn>>;

beforeEach(async () => { await setLocale("en"); mocked.readme.mockReset(); mocked.readmeSave.mockReset(); });
afterEach(cleanup);
const settle = async () => { await act(async () => {}); await act(async () => {}); };
const view = (readonly = false) => {
  const props = { onDirty: vi.fn(), onSaved: vi.fn(), toast: vi.fn() };
  render(<ReadmeView project="p" lib="ip" readonly={readonly} {...props} />);
  return props;
};

it("renders the README and saves an edit from the version it loaded", async () => {
  mocked.readme.mockResolvedValue({ text: "# ip\n\n## inv\nAn inverter.", sha: "s1", readonly: false });
  mocked.readmeSave.mockResolvedValue({ text: "# ip\n\nnew", sha: "s2", readonly: false });
  const props = view();
  await settle();
  expect(mocked.readme).toHaveBeenCalledWith("p", "ip");
  expect(screen.getByRole("heading", { level: 2 }).textContent).toBe("inv");

  fireEvent.click(screen.getByRole("button", { name: t("readme:edit") }));
  const box = screen.getByRole("textbox", { name: t("readme:textLabel", { lib: "ip" }) });
  fireEvent.change(box, { target: { value: "# ip\n\nnew" } });
  expect(props.onDirty).toHaveBeenLastCalledWith(true);
  fireEvent.click(screen.getByRole("button", { name: t("readme:save") }));
  await settle();
  expect(mocked.readmeSave).toHaveBeenCalledWith("p", "ip", { text: "# ip\n\nnew", base: "s1", reason: null });
  expect(props.onSaved).toHaveBeenCalled();
  expect(props.onDirty).toHaveBeenLastCalledWith(false);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByText("new")).toBeTruthy();
});

it("keeps the edit and offers the current version when the README changed meanwhile (409)", async () => {
  mocked.readme.mockResolvedValueOnce({ text: "old", sha: "s1", readonly: false })
    .mockResolvedValueOnce({ text: "theirs", sha: "s3", readonly: false });
  mocked.readmeSave.mockRejectedValue(new ApiError(409, "the README of ip changed meanwhile"));
  view();
  await settle();
  fireEvent.click(screen.getByRole("button", { name: t("readme:edit") }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "mine" } });
  fireEvent.click(screen.getByRole("button", { name: t("readme:save") }));
  await settle();
  const alert = screen.getByRole("alert");
  expect(alert.textContent).toContain(t("readme:conflict"));
  expect(alert.textContent).toContain("changed meanwhile");
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("mine");
  fireEvent.click(screen.getByRole("button", { name: t("readme:reload") }));
  await settle();
  expect(screen.queryByRole("alert")).toBeNull();
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("theirs");
});

it("is view-only for a read-only library, and says so", async () => {
  mocked.readme.mockResolvedValue({ text: "dep text", sha: "s", readonly: true });
  view();
  await settle();
  expect(screen.getByText("dep text")).toBeTruthy();
  expect(screen.queryByRole("button", { name: t("readme:edit") })).toBeNull();
  expect(screen.queryByRole("button", { name: t("readme:undo") })).toBeNull();
  expect(screen.getByText(t("readme:readOnly"))).toBeTruthy();
});

it("creates a missing README of a writable library (base null), and only says so for a read-only one", async () => {
  mocked.readme.mockRejectedValue(new ApiError(404, "no README.md"));
  mocked.readmeSave.mockResolvedValue({ text: "# ip\n\nwhy", sha: "s9", readonly: false });
  view();
  await settle();
  expect(screen.getByText(t("readme:creating"))).toBeTruthy();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "# ip\n\nwhy" } });
  fireEvent.click(screen.getByRole("button", { name: t("readme:save") }));
  await settle();
  expect(mocked.readmeSave).toHaveBeenCalledWith("p", "ip", { text: "# ip\n\nwhy", base: null, reason: null });
  cleanup();

  view(true);
  await settle();
  expect(screen.getByText(t("readme:none"))).toBeTruthy();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: t("readme:save") })).toBeNull();
});

it("shows a refusal of a read-only write (403) as an error", async () => {
  mocked.readme.mockResolvedValue({ text: "x", sha: "s1", readonly: false });
  mocked.readmeSave.mockRejectedValue(new ApiError(403, "library is read-only"));
  const props = view();
  await settle();
  fireEvent.click(screen.getByRole("button", { name: t("readme:edit") }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "y" } });
  fireEvent.click(screen.getByRole("button", { name: t("readme:save") }));
  await settle();
  expect(props.toast).toHaveBeenCalledWith(expect.anything(), "error");
  expect(screen.queryByRole("alert")).toBeNull();
});

it("undoes through the library's log, back to no README", async () => {
  mocked.readme.mockResolvedValue({ text: "# ip", sha: "s1", readonly: false, undo: { undo: true, redo: false } });
  mocked.readmeStep.mockResolvedValue({ text: "", sha: null, readonly: false, undo: { undo: false, redo: true } });
  const props = view();
  await settle();
  fireEvent.click(screen.getByRole("button", { name: t("readme:undo") }));
  await settle();
  expect(mocked.readmeStep).toHaveBeenCalledWith("p", "ip", "undo");
  expect(props.onSaved).toHaveBeenCalled();
  expect(screen.getByText(t("readme:creating"))).toBeTruthy();
  expect((screen.getByRole("button", { name: t("readme:redo") }) as HTMLButtonElement).disabled).toBe(false);
});

it("treats a save that left no file (an empty text deletes README.md) as no README", async () => {
  mocked.readme.mockResolvedValue({ text: "# ip", sha: "s1", readonly: false });
  mocked.readmeSave.mockResolvedValue({ text: "", sha: null, readonly: false, undo: { undo: true, redo: false } });
  const props = view();
  await settle();
  fireEvent.click(screen.getByRole("button", { name: t("readme:edit") }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: t("readme:save") }));
  await settle();
  expect(props.toast).toHaveBeenCalledWith(expect.objectContaining({ key: "readme:deleted" }), "info");
  expect(screen.getByText(t("readme:creating"))).toBeTruthy();
  expect(screen.queryByRole("button", { name: t("readme:edit") })).toBeNull();
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("# ip\n\n");
});
