// @vitest-environment jsdom
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Markdown, parseBlocks, safeHref, slug } from "./markdown";

afterEach(cleanup);
const md = (text: string, onAnchor?: (id: string) => void) => render(<div data-testid="md"><Markdown text={text} onAnchor={onAnchor} /></div>).container;

it("reads ATX headings, paragraphs and inline marks", () => {
  const c = md("# Title #\n\n## Second\nA **bold** and *it* and `x < y` and _em_ but sky130_fd_sc_hd stays.\nnext line\n\n###### six");
  expect(c.querySelector("h1")!.textContent).toBe("Title");
  expect(c.querySelector("h2")!.textContent).toBe("Second");
  expect(c.querySelector("h6")!.textContent).toBe("six");
  const p = c.querySelector("p")!;
  expect(p.querySelector("strong")!.textContent).toBe("bold");
  expect([...p.querySelectorAll("em")].map((e) => e.textContent)).toEqual(["it", "em"]);
  expect(p.querySelector("code")!.textContent).toBe("x < y");
  expect(p.textContent).toContain("sky130_fd_sc_hd stays. next line");
});

it("nests lists, ordered and not", () => {
  const c = md("- one\n- two\n  - two.a\n  - two.b\n    1. deep\n- three\n\n3. c\n4. d");
  const top = c.querySelector("ul")!;
  expect(top.children).toHaveLength(3);
  const nested = top.children[1].querySelector("ul")!;
  expect([...nested.children].map((li) => li.firstChild!.textContent)).toEqual(["two.a", "two.b"]);
  expect(nested.querySelector("ol li")!.textContent).toBe("deep");
  const ol = c.querySelector("[data-testid=md] > ol")!;
  expect(ol.getAttribute("start")).toBe("3");
  expect(ol.children).toHaveLength(2);
  expect(top.querySelector("p")).toBeNull();     // tight
});

it("reads GFM pipe tables with alignment, code with pipes and inline marks", () => {
  const c = md("| Pin | Dir | Note |\n|:----|:---:|----:|\n| `a\\|b` | in | **x** |\n| y | out |\n\nafter");
  const th = [...c.querySelectorAll("th")].map((x) => x.textContent);
  expect(th).toEqual(["Pin", "Dir", "Note"]);
  const rows = [...c.querySelectorAll("tbody tr")];
  expect(rows).toHaveLength(2);
  expect(rows[0].querySelector("code")!.textContent).toBe("a|b");
  expect(rows[0].querySelector("strong")!.textContent).toBe("x");
  expect(rows[1].children).toHaveLength(3);
  expect((c.querySelectorAll("th")[1] as HTMLElement).style.textAlign).toBe("center");
  expect((c.querySelectorAll("th")[2] as HTMLElement).style.textAlign).toBe("right");
  expect(c.querySelector("p")!.textContent).toBe("after");
});

it("keeps fenced code verbatim, also what looks like markdown or HTML", () => {
  const c = md("```verilog\nmodule a; // **no**\n  <b>x</b>\n```\n~~~\nb\n~~~");
  const pres = c.querySelectorAll("pre");
  expect(pres).toHaveLength(2);
  expect(pres[0].getAttribute("data-lang")).toBe("verilog");
  expect(pres[0].textContent).toBe("module a; // **no**\n  <b>x</b>");
  expect(pres[0].querySelector("b, strong")).toBeNull();
  expect(pres[1].textContent).toBe("b");
});

it("shows raw HTML as text, never as elements", () => {
  const c = md('<script>alert(1)</script>\n\n<img src="https://evil.example/x.png" onerror="alert(1)">\n\nA <b>tag</b> &amp; more');
  expect(c.querySelector("script, img, b")).toBeNull();
  expect(c.textContent).toContain("<script>alert(1)</script>");
  expect(c.textContent).toContain("A <b>tag</b> & more");
});

it("makes links only of http(s), mailto and relative targets, opened in a new tab", () => {
  const c = md("[ok](https://example.org/a \"t\") [m](mailto:a@b.c) [rel](docs/x.md) [js](javascript:alert(1)) [tab](java\tscript:x) "
    + "[data](data:text/html,x) [pr](//evil.example) <https://auto.example> see https://bare.example/p.");
  const links = [...c.querySelectorAll("a")];
  expect(links.map((a) => a.getAttribute("href"))).toEqual(["https://example.org/a", "mailto:a@b.c", "docs/x.md", "https://auto.example", "https://bare.example/p"]);
  for (const a of links) { expect(a.getAttribute("target")).toBe("_blank"); expect(a.getAttribute("rel")).toBe("noopener noreferrer"); }
  expect(c.textContent).toContain("js");          // the text stays, without a link
  expect(c.innerHTML).not.toContain("javascript:");
  expect(safeHref("JavaScript:alert(1)")).toBeNull();
  expect(safeHref(" vbscript:x")).toBeNull();
  expect(safeHref("HTTPS://x.org")).toBe("HTTPS://x.org");
  expect(safeHref("./a:b")).toBe("./a:b");
});

it("never loads an image: its alt text, as a link to it", () => {
  const c = md("![block diagram](https://example.org/d.png) ![bad](javascript:x)");
  expect(c.querySelector("img")).toBeNull();
  const a = c.querySelector("a.mdimage")!;
  expect(a.textContent).toBe("block diagram");
  expect(a.getAttribute("href")).toBe("https://example.org/d.png");
  expect(c.querySelector("span.mdimage")!.textContent).toBe("bad");
});

it("reads blockquotes, horizontal rules and in-page anchors", () => {
  const onAnchor = vi.fn();
  const c = md("> quoted **x**\nlazy\n> - item\n\n---\n\n## Design decisions\n\n[go](#design-decisions)", onAnchor);
  const q = c.querySelector("blockquote")!;
  expect(q.querySelector("p")!.textContent).toBe("quoted x lazy");
  expect(q.querySelector("li")!.textContent).toBe("item");
  expect(c.querySelector("hr")).toBeTruthy();
  expect(c.querySelector("h2")!.getAttribute("data-anchor")).toBe("design-decisions");
  const a = [...c.querySelectorAll("a")].find((x) => x.textContent === "go")!;
  expect(a.getAttribute("target")).toBeNull();
  fireEvent.click(a);
  expect(onAnchor).toHaveBeenCalledWith("design-decisions");
  expect(slug("The `inv_1` cell!")).toBe("the-inv_1-cell");
});

it("survives deep nesting and unclosed marks", () => {
  expect(() => parseBlocks(">".repeat(500) + " x")).not.toThrow();
  const c = md("**open *and `tick and [link](");
  expect(c.textContent).toBe("**open *and `tick and [link](");
});

it("parses hostile lines and paragraphs in linear time", () => {
  const timed = (f: () => unknown) => { const t0 = performance.now(); f(); return performance.now() - t0; };
  // block patterns: a fence or heading line with a long run of spaces (backtracking would take minutes)
  expect(timed(() => parseBlocks("```" + " ".repeat(20000) + "`"))).toBeLessThan(1000);
  expect(timed(() => parseBlocks("# a" + " ".repeat(100000) + "b"))).toBeLessThan(1000);
  expect(timed(() => parseBlocks("| a |\n|" + " ".repeat(50000) + "x"))).toBeLessThan(1000);
  // inline: openers without closers, each of which once rescanned the rest of the paragraph
  for (const s of ["*a ".repeat(40000), " _a".repeat(40000), "![a](".repeat(40000), "[a ".repeat(40000), "`` `a".repeat(20000)]) {
    expect(timed(() => render(<Markdown text={s} />))).toBeLessThan(3000);
    cleanup();
  }
});

it("draws no header row for a table whose header cells are all empty (a key/value table)", () => {
  const c = md("| | |\n|---|---|\n| Package | ip 0.1 |");
  expect(c.querySelector("thead")).toBeNull();
  expect([...c.querySelectorAll("tbody td")].map((x) => x.textContent)).toEqual(["Package", "ip 0.1"]);
});

it("keeps fences, headings and tables as before after the linear rewrite", () => {
  expect(parseBlocks("```js  \nx\n```")[0]).toEqual({ k: "code", lang: "js", text: "x" });
  expect(parseBlocks("```a`b")[0].k).toBe("para");                  // a backtick in the info: inline code, no fence
  expect(parseBlocks("## top ##")[0]).toEqual({ k: "heading", level: 2, text: "top" });
  expect(parseBlocks("# C#")[0]).toEqual({ k: "heading", level: 1, text: "C#" });
  expect(parseBlocks("#notaheading")[0].k).toBe("para");
  expect(parseBlocks("a | b\n--- | :-:\n1 | 2")[0].k).toBe("table");
  const c = md("a ` x ` b *c [d](https://e.example) f*");
  expect(c.querySelector("code")!.textContent).toBe("x");
  expect(c.querySelector("em a")!.getAttribute("href")).toBe("https://e.example");
});
