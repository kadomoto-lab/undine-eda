// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { cellOf, cellRel, decodeCell, encodeCell, isCanonical, parseRef, symRef } from "./cellpath";
import { writtenFile } from "./App";

// The same cases as server/tests/test_cellpath.py: the client reads paths and references the way the server writes them.
describe("cell names as folder names", () => {
  it("keeps a plain name and %-quotes anything else like the server", () => {
    expect(encodeCell("inv_1")).toBe("inv_1");
    expect(encodeCell("a+b$c-d.e")).toBe("a+b$c-d.e");
    expect(encodeCell("a/b")).toBe("a%2Fb");
    expect(encodeCell("a b")).toBe("a%20b");
    expect(encodeCell(".x")).toBe("%2Ex");
    expect(encodeCell("a~b")).toBe("a~b");                         // Python's quote keeps ~
    expect(encodeCell("μ")).toBe("%CE%BC");
    expect(() => encodeCell("")).toThrow();
  });

  it("decodes, and takes only the canonical spelling as a cell folder", () => {
    expect(decodeCell("a%2Fb")).toBe("a/b");
    expect(decodeCell("%zz")).toBeNull();
    expect(isCanonical("a%2Fb")).toBe(true);
    expect(isCanonical("%41")).toBe(false);                         // a second spelling of A
    expect(isCanonical(".x")).toBe(false);
    expect(isCanonical("")).toBe(false);
    expect(cellRel("a/b", ".oas")).toBe("a%2Fb/a%2Fb.oas");
  });
});

describe("cellOf", () => {
  it("reads <cell>/<cell><suffix> only", () => {
    expect(cellOf("inv/inv.sch")).toEqual(["inv", ".sch"]);
    expect(cellOf("inv/inv.netlist.yaml")).toEqual(["inv", ".netlist.yaml"]);
    expect(cellOf("a%2Fb/a%2Fb.oas")).toEqual(["a/b", ".oas"]);
    expect(cellOf("inv.sch")).toBeNull();                           // flat
    expect(cellOf("inv/other.sch")).toBeNull();                     // another file in the folder
    expect(cellOf("inv/inv.txt")).toBeNull();
    expect(cellOf("inv/sub/inv.sch")).toBeNull();
    expect(cellOf(".git/.git.sch")).toBeNull();
    expect(cellOf("%41/%41.sch")).toBeNull();
    expect(cellOf("inv/inv.sv", [".sch"])).toBeNull();
  });
});

describe("symbol references", () => {
  it("writes lib/cell/cell.sym", () => {
    expect(symRef("mylib", "inv")).toBe("mylib/inv/inv.sym");
    expect(symRef("l", "a b")).toBe("l/a%20b/a%20b.sym");
  });

  it("reads folder references and leaves flat, PDK and device references alone", () => {
    expect(parseRef("mylib/inv/inv.sym")).toEqual({ lib: "mylib", cell: "inv" });
    expect(parseRef("/x/libs/mylib/inv/inv.sym")).toEqual({ lib: "mylib", cell: "inv" });
    expect(parseRef("inv/inv.sym")).toBeNull();
    expect(parseRef("./inv/inv.sym")).toBeNull();
    expect(parseRef("../inv/inv.sym")).toEqual({ lib: null, cell: "inv" });
    expect(parseRef("sky130_fd_pr/nfet_01v8.sym")).toBeNull();
    expect(parseRef("devices/ipin.sym")).toBeNull();
    expect(parseRef("inv.sym")).toBeNull();
    expect(parseRef("lib/inv.sym")).toBeNull();
    expect(parseRef("mylib/inv/inv.sch")).toBeNull();
    expect(parseRef("mylib/inv/inv.sch", [".sym", ".sch"])).toEqual({ lib: "mylib", cell: "inv" });
  });
});

describe("writtenFile (the files a merge wrote)", () => {
  const libs = ["l", "ip"];
  it("places a cell folder's view files", () => {
    expect(writtenFile("libs/l/amp/amp.sch", libs)).toEqual({ lib: "l", cell: "amp", kind: "schematic" });
    expect(writtenFile("libs/l/amp/amp.intent.yaml", libs)).toEqual({ lib: "l", cell: "amp", kind: "intent" });
    expect(writtenFile("libs/l/amp/amp.netlist.yaml", libs)).toEqual({ lib: "l", cell: "amp", kind: "netlist" });
    expect(writtenFile("libs/l/ctr/ctr.v", libs)).toEqual({ lib: "l", cell: "ctr", kind: "rtl" });
    expect(writtenFile("libs/l/a%2Fb/a%2Fb.oas", libs)).toEqual({ lib: "l", cell: "a/b", kind: "layout" });
    expect(writtenFile("elsewhere/x/amp/amp.sym", libs)).toEqual({ lib: null, cell: "amp", kind: "symbol" });
  });

  it("places READMEs and logs, and nothing else", () => {
    expect(writtenFile("libs/ip/README.md", libs)).toEqual({ lib: "ip", cell: "", kind: "readme" });
    expect(writtenFile("README.md", libs)).toBeNull();
    expect(writtenFile("libs/l/ip/README.md", libs)).toBeNull();    // in cell folder `ip` of library l
    expect(writtenFile("history/l.jsonl", libs)).toEqual({ lib: "l", cell: null, kind: "log" });
    expect(writtenFile("libs/l/amp.sch", libs)).toBeNull();          // a flat file is no cell's
    expect(writtenFile("libs/l/amp/notes.sch", libs)).toBeNull();
    expect(writtenFile("libs/l/amp/run/amp.sch", libs)).toBeNull();
  });
});
