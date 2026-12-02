// A small Markdown renderer for library READMEs (libs/<lib>/README.md). A README comes with a dependency, so it is
// another author's text: it is built as React elements only (never innerHTML), raw HTML in it stays text, no image is
// loaded (its alt text and link instead), and a link is one only for http(s), mailto and relative targets.
// What it reads: ATX headings, paragraphs, **bold** / *italic*, `code`, fenced code, nested lists, GFM pipe tables,
// blockquotes, horizontal rules, links and autolinks.
import { Fragment, type ReactNode } from "react";
import { Image as ImageIcon } from "lucide-react";

type Align = "left" | "center" | "right" | null;
export type Block =
  | { k: "heading"; level: number; text: string }
  | { k: "para"; text: string }
  | { k: "code"; lang: string; text: string }
  | { k: "hr" }
  | { k: "quote"; blocks: Block[] }
  | { k: "list"; ordered: boolean; start: number; tight: boolean; items: Block[][] }
  | { k: "table"; align: Align[]; head: string[]; rows: string[][] };

// nesting deeper than this (quotes in lists in quotes ...) is shown as text: a hostile README cannot exhaust the stack
const MAX_DEPTH = 16;

// The patterns are linear: no two quantifiers that can share the same characters (a README is another author's text,
// and one long line of spaces must not freeze the tab); what is optional at a line's end is trimmed in code.
const FENCE_RE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const HEADING_RE = /^ {0,3}(#{1,6})(?:[ \t]+(.*))?$/;
const HR = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const QUOTE = /^ {0,3}> ?(.*)$/;
const ITEM = /^( {0,})([-*+]|\d{1,9}[.)])(?:[ \t]+(.*))?$/;
const DELIM_CELL = /^:?-+:?$/;

/** A fence opening line: its marks and info string (whose first word is the language); null for none. A backtick
 * fence's info has no backtick (CommonMark: "```a`" is inline code). */
function fence(s: string): { mark: string; info: string } | null {
  const m = FENCE_RE.exec(s);
  if (!m) return null;
  const info = m[2].trim();
  return m[1][0] === "`" && info.includes("`") ? null : { mark: m[1], info };
}
/** An ATX heading line: its level and text without the closing #s; null for none. */
function heading(s: string): { level: number; text: string } | null {
  const m = HEADING_RE.exec(s);
  if (!m) return null;
  let t = (m[2] ?? "").trimEnd(), j = t.length;
  while (j > 0 && t[j - 1] === "#") j--;
  if (j === 0 || t[j - 1] === " " || t[j - 1] === "\t") t = t.slice(0, j).trimEnd();       // "# a ##": the closing run
  return { level: m[1].length, text: t };
}
/** A table's delimiter row (|:--|--:|), checked cell by cell. */
function delimRow(s: string): boolean {
  let t = s.trim();
  if (t.startsWith("|")) t = t.slice(1);
  if (t.endsWith("|")) t = t.slice(0, -1);
  return t.split("|").every((c) => DELIM_CELL.test(c.trim()));
}

const indentOf = (s: string) => s.length - s.trimStart().length;
const blank = (s: string) => !s.trim();
const tableStart = (lines: string[], i: number) => i + 1 < lines.length && lines[i].includes("|") && delimRow(lines[i + 1])
  && lines[i + 1].includes("-") && (lines[i + 1].includes("|") || lines[i].trim().startsWith("|"));
/** Whether a line starts a block other than a paragraph (it ends a paragraph before it). */
const startsBlock = (lines: string[], i: number) => {
  const s = lines[i];
  return !!fence(s) || !!heading(s) || HR.test(s) || QUOTE.test(s) || (ITEM.test(s) && !!ITEM.exec(s)![3]) || tableStart(lines, i);
};

export function parseBlocks(text: string): Block[] {
  return blocks(text.replace(/\r\n?/g, "\n").replace(/\t/g, "    ").split("\n"), 0);
}

function blocks(lines: string[], depth: number): Block[] {
  const out: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const s = lines[i];
    if (blank(s)) { i++; continue; }
    let f: ReturnType<typeof fence>, h: ReturnType<typeof heading>;
    if ((f = fence(s))) {
      const mark = f.mark, ind = indentOf(s), body: string[] = [];
      i++;
      const closes = (l: string) => { const t = l.trim(); return indentOf(l) < 4 && t.length >= mark.length && t === mark[0].repeat(t.length); };
      while (i < lines.length && !closes(lines[i])) {
        body.push(lines[i].slice(Math.min(ind, indentOf(lines[i]))));
        i++;
      }
      i++;                                           // the closing fence (or the end of the text)
      out.push({ k: "code", lang: f.info.split(/\s/)[0] ?? "", text: body.join("\n") });
    } else if ((h = heading(s))) {
      out.push({ k: "heading", level: h.level, text: h.text });
      i++;
    } else if (HR.test(s)) {
      out.push({ k: "hr" });
      i++;
    } else if (QUOTE.test(s)) {
      const body: string[] = [];
      // a quote's lines; a paragraph line without ">" right after one with text continues it (lazy)
      while (i < lines.length && (QUOTE.test(lines[i]) || (!blank(lines[i]) && body.length && !blank(body[body.length - 1]) && !startsBlock(lines, i)))) {
        const q = QUOTE.exec(lines[i]);
        body.push(q ? q[1] : lines[i]);
        i++;
      }
      out.push(depth < MAX_DEPTH ? { k: "quote", blocks: blocks(body, depth + 1) } : { k: "para", text: body.join("\n") });
    } else if (tableStart(lines, i)) {
      const head = cells(s), align = cells(lines[i + 1]).map((c): Align => {
        const l = c.startsWith(":"), r = c.endsWith(":");
        return l && r ? "center" : r ? "right" : l ? "left" : null;
      });
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && !blank(lines[i]) && lines[i].includes("|") && !startsBlock(lines, i)) {
        const r = cells(lines[i]);
        rows.push(head.map((_, j) => r[j] ?? ""));
        i++;
      }
      out.push({ k: "table", align: head.map((_, j) => align[j] ?? null), head, rows });
    } else if (ITEM.test(s) && depth < MAX_DEPTH) {
      i = list(lines, i, depth, out);
    } else {
      const body = [s];
      i++;
      while (i < lines.length && !blank(lines[i]) && !startsBlock(lines, i)) body.push(lines[i++]);
      out.push({ k: "para", text: body.map((l) => l.trimStart()).join("\n") });
    }
  }
  return out;
}

/** A list from line i: its items' lines (indented under the marker, or a paragraph's lazy continuation) parsed as
 * blocks; returns the line after it. */
function list(lines: string[], i: number, depth: number, out: Block[]): number {
  const first = ITEM.exec(lines[i])!;
  const base = first[1].length, ordered = /\d/.test(first[2]), kind = ordered ? first[2].slice(-1) : first[2];
  const items: Block[][] = [];
  let tight = true;
  const same = (m: RegExpExecArray | null): m is RegExpExecArray => !!m && m[1].length === base && (/\d/.test(m[2]) ? m[2].slice(-1) : m[2]) === kind;
  while (i < lines.length) {
    const m = ITEM.exec(lines[i]);
    if (!same(m)) break;
    const content = base + m[2].length + 1 + (m[3] ? Math.min(indentOf(m[3]), 3) : 0);
    const within = Math.min(content, base + 2);       // nested lists indented two spaces are common in READMEs
    const body = [m[3]?.trimStart() ?? ""];
    i++;
    while (i < lines.length) {
      const s = lines[i];
      if (blank(s)) {
        // a blank line stays in the item when an indented line follows it
        let j = i;
        while (j < lines.length && blank(lines[j])) j++;
        if (j < lines.length && indentOf(lines[j]) >= within) { for (; i < j; i++) body.push(""); continue; }
        break;
      }
      if (indentOf(s) >= within) { body.push(s.slice(Math.min(indentOf(s), content))); i++; continue; }
      if (!blank(body[body.length - 1]) && !startsBlock(lines, i)) { body.push(s.trimStart()); i++; continue; }   // lazy
      break;
    }
    // a blank line in an item before more of its text (not before a nested list) makes the list loose
    if (body.some((l, k) => blank(l) && k + 1 < body.length && !blank(body[k + 1]) && !ITEM.test(body[k + 1]))) tight = false;
    items.push(blocks(body, depth + 1));
    // a blank line between two items makes the list loose
    if (i < lines.length && blank(lines[i])) {
      let j = i;
      while (j < lines.length && blank(lines[j])) j++;
      if (j < lines.length && same(ITEM.exec(lines[j]))) { tight = false; i = j; continue; }
      break;
    }
  }
  out.push({ k: "list", ordered, start: ordered ? parseInt(first[2], 10) : 1, tight, items });
  return i;
}

/** A table row's cells: split at "|" that is neither escaped nor in a code span; the outer pipes dropped. */
function cells(row: string): string[] {
  let s = row.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
  const out: string[] = [];
  let cur = "", tick = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "\\" && s[i + 1] === "|") { cur += "|"; i++; continue; }
    if (c === "`") {
      let n = 0;
      while (s[i + n] === "`") n++;
      tick = tick === 0 ? n : tick === n ? 0 : tick;
      cur += "`".repeat(n);
      i += n - 1;
      continue;
    }
    if (c === "|" && !tick) { out.push(cur.trim()); cur = ""; continue; }
    cur += c;
  }
  out.push(cur.trim());
  return out;
}

// ------------------------------------------------------------------ links

/** The target a link may have: http(s), mailto, or relative (no scheme); null for anything else (javascript:, data:,
 * vbscript:, a protocol-relative //host, a target with control characters a browser would drop to find a scheme). */
export function safeHref(url: string): string | null {
  const u = url.trim();
  if (!u || /[\u0000-\u001f\u007f\s\\]/.test(u)) return null;
  if (/^(https?:\/\/|mailto:)/i.test(u)) return u;
  if (u.startsWith("//")) return null;
  const scheme = /^([^/?#]*):/.exec(u);
  return scheme ? null : u;
}

/** A heading's anchor as GitHub makes it ("Design decisions" -> "design-decisions"), for in-page links (#...). */
export function slug(text: string): string {
  // a heading's first 500 characters: the link pattern below rescans from each "[", and an anchor needs no more
  return text.slice(0, 500).replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/[`*]/g, "").toLowerCase().trim().replace(/[^\p{L}\p{N}\s_-]/gu, "").replace(/\s/g, "-");
}

// ------------------------------------------------------------------ inline

const ENTITIES: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", "#39": "'" };
const decode = (s: string) => s.replace(/&(amp|lt|gt|quot|apos|nbsp|#39);/g, (_, e: string) => ENTITIES[e]);
const PUNCT = /[!-/:-@[-`{-~]/;
// sticky: matched at lastIndex, without slicing the rest of the text for each character
const AUTOLINK = /<((?:https?:\/\/|mailto:)[^\s<>]+)>/iy;
const BARE = /https?:\/\/[^\s<>]*[^\s<>.,:;"')\]*_~]/iy;

interface InlineOpts { onAnchor?: (id: string) => void }

// Inline parsing is linear in the text (with MAX_DEPTH nested passes at most): a scan for a closer that may not exist
// is done once per text, not once per opener ("*a " or "[a" repeated would otherwise freeze the tab).

/** The matching closer of each opener ("[" -> "]", "(" -> ")"), nested ones counted and escapes skipped, in one pass;
 * brackets skip code spans (a "]" in `code` closes nothing). */
function pairs(s: string, open: string, close: string, code: boolean): Map<number, number> {
  const out = new Map<number, number>(), stack: number[] = [];
  for (let j = 0; j < s.length; j++) {
    const c = s[j];
    if (c === "\\") { j++; continue; }
    if (code && c === "`") { const e = s.indexOf("`", j + 1); if (e > 0) j = e; continue; }
    if (c === open) stack.push(j);
    else if (c === close && stack.length) out.set(stack.pop()!, j);
  }
  return out;
}

interface Scan { brackets: Map<number, number>; parens: Map<number, number>; noTick: Set<number>; noClose: Map<string, number> }

/** "(url "title")" at i: the url and the index after ")"; null for none. */
function destination(s: string, i: number, sc: Scan): { url: string; end: number } | null {
  const j = s[i] === "(" ? sc.parens.get(i) : undefined;
  if (j === undefined) return null;
  let inner = s.slice(i + 1, j).trim();
  const t = /^(\S+)\s+(?:"[^"]*"|'[^']*'|\([^)]*\))$/.exec(inner);
  if (t) inner = t[1];
  if (inner.startsWith("<") && inner.endsWith(">")) inner = inner.slice(1, -1);
  return { url: inner, end: j + 1 };
}

function link(href: string, children: ReactNode, key: number, o: InlineOpts, cls?: string): ReactNode {
  const safe = safeHref(href);
  if (!safe) return <span key={key} className={cls}>{children}</span>;
  if (safe.startsWith("#")) {
    return <a key={key} className={cls} href={safe} onClick={(e) => { e.preventDefault(); o.onAnchor?.(decodeURIComponent(safe.slice(1))); }}>{children}</a>;
  }
  return <a key={key} className={cls} href={safe} target="_blank" rel="noopener noreferrer">{children}</a>;
}

export function inline(s: string, o: InlineOpts = {}, depth = 0): ReactNode[] {
  const out: ReactNode[] = [];
  let buf = "";
  const flush = () => { if (buf) { out.push(decode(buf)); buf = ""; } };
  const push = (n: ReactNode) => { flush(); out.push(n); };
  const inner = (t: string) => depth < MAX_DEPTH ? inline(t, o, depth + 1) : [t];
  const sc: Scan = { brackets: pairs(s, "[", "]", true), parens: pairs(s, "(", ")", false), noTick: new Set(), noClose: new Map() };
  let i = 0;
  while (i < s.length) {
    const c = s[i];
    if (c === "\\" && i + 1 < s.length && PUNCT.test(s[i + 1])) { buf += s[i + 1]; i += 2; continue; }
    if (c === "\\" && s[i + 1] === "\n") { push(<br key={out.length} />); i += 2; continue; }
    if (c === "\n") {
      if (buf.endsWith("  ")) { buf = buf.trimEnd(); push(<br key={out.length} />); } else buf += " ";
      i++;
      continue;
    }
    if (c === "`") {
      let n = 0;
      while (s[i + n] === "`") n++;
      const fence = "`".repeat(n);
      let e = sc.noTick.has(n) ? -1 : s.indexOf(fence, i + n);
      while (e >= 0 && s[e + n] === "`") { let k = e; while (s[k] === "`") k++; e = s.indexOf(fence, k); }
      if (e < 0) sc.noTick.add(n);                   // no run of n later: none after any later opener either
      if (e >= 0) {
        let code = s.slice(i + n, e).replace(/\n/g, " ");
        if (code.length > 2 && code[0] === " " && code.endsWith(" ") && code.trim()) code = code.slice(1, -1);
        push(<code key={out.length}>{code}</code>);
        i = e + n;
        continue;
      }
      buf += fence;
      i += n;
      continue;
    }
    let m: RegExpExecArray | null;
    AUTOLINK.lastIndex = i;
    if (c === "<" && (m = AUTOLINK.exec(s))) { push(link(m[1], m[1], out.length, o)); i += m[0].length; continue; }
    BARE.lastIndex = i;
    if ((c === "h" || c === "H") && !/[\p{L}\p{N}]/u.test(s[i - 1] ?? "") && (m = BARE.exec(s))) {
      push(link(m[0], m[0], out.length, o));
      i += m[0].length;
      continue;
    }
    if (c === "!" && s[i + 1] === "[" || c === "[") {
      const open = c === "!" ? i + 1 : i;
      const close = sc.brackets.get(open) ?? -1, d = close > 0 ? destination(s, close + 1, sc) : null;
      if (d) {
        const label = s.slice(open + 1, close);
        // an image is never loaded (a README is another author's: a remote image would tell its server who reads it):
        // its alt text, a link to it
        push(c === "!" ? link(d.url, <><ImageIcon size={12} aria-hidden />{inner(label || d.url)}</>, out.length, o, "mdimage")
          : link(d.url, inner(label), out.length, o));
        i = d.end;
        continue;
      }
    }
    if (c === "*" || c === "_") {
      let n = 0;
      while (s[i + n] === c) n++;
      const before = s[i - 1] ?? " ";
      // "_" inside a word (sky130_fd_sc_hd) is no emphasis
      if (n <= 3 && !(c === "_" && /[\p{L}\p{N}]/u.test(before)) && s[i + n] && !/\s/.test(s[i + n])) {
        const e = closing(s, i + n, c, n, sc);
        if (e > 0) {
          const body = inner(s.slice(i + n, e));
          push(n === 1 ? <em key={out.length}>{body}</em> : n === 2 ? <strong key={out.length}>{body}</strong>
            : <strong key={out.length}><em>{body}</em></strong>);
          i = e + n;
          continue;
        }
      }
      buf += c.repeat(n);
      i += n;
      continue;
    }
    buf += c;
    i++;
  }
  flush();
  return out;
}

/** Where emphasis opened with n marks c at i closes: a run of exactly n not after a space (for "_" not inside a word);
 * code spans skipped; -1 for none. A scan that found none is remembered: a later opener of the same marks has none
 * either, so it fails at once. */
function closing(s: string, from: number, c: string, n: number, sc: Scan): number {
  const key = c + n, none = sc.noClose.get(key);
  if (none !== undefined && from >= none) return -1;
  const e = scanClosing(s, from, c, n);
  if (e < 0) sc.noClose.set(key, Math.min(from, none ?? from));
  return e;
}
function scanClosing(s: string, from: number, c: string, n: number): number {
  for (let j = from; j < s.length; j++) {
    const x = s[j];
    if (x === "\\") { j++; continue; }
    if (x === "`") { const e = s.indexOf("`", j + 1); if (e > 0) { j = e; continue; } }
    if (x !== c) continue;
    let k = 0;
    while (s[j + k] === c) k++;
    if (k === n && j > from && !/\s/.test(s[j - 1]) && !(c === "_" && /[\p{L}\p{N}]/u.test(s[j + k] ?? ""))) return j;
    j += k - 1;
  }
  return -1;
}

// ------------------------------------------------------------------ blocks to elements

function render(bs: Block[], o: InlineOpts, tight = false): ReactNode[] {
  return bs.map((b, i) => {
    switch (b.k) {
      case "heading": {
        const H = `h${b.level}` as "h1";
        return <H key={i} data-anchor={slug(b.text)}>{inline(b.text, o)}</H>;
      }
      case "para": return tight ? <Fragment key={i}>{inline(b.text, o)}</Fragment> : <p key={i}>{inline(b.text, o)}</p>;
      case "code": return <pre key={i} className="mdcode" data-lang={b.lang || undefined}><code>{b.text}</code></pre>;
      case "hr": return <hr key={i} />;
      case "quote": return <blockquote key={i}>{render(b.blocks, o)}</blockquote>;
      case "list": {
        const items = b.items.map((it, j) => <li key={j}>{render(it, o, b.tight)}</li>);
        return b.ordered ? <ol key={i} start={b.start !== 1 ? b.start : undefined}>{items}</ol> : <ul key={i}>{items}</ul>;
      }
      // A header of empty cells (`| | |`, a key/value table) draws no header row
      case "table": return (
        <div key={i} className="mdtable">
          <table>
            {b.head.some((h) => h.trim()) && <thead><tr>{b.head.map((h, j) => <th key={j} style={b.align[j] ? { textAlign: b.align[j]! } : undefined}>{inline(h, o)}</th>)}</tr></thead>}
            <tbody>{b.rows.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j} style={b.align[j] ? { textAlign: b.align[j]! } : undefined}>{inline(c, o)}</td>)}</tr>)}</tbody>
          </table>
        </div>
      );
    }
  });
}

/** A Markdown text as elements. onAnchor: an in-page link (#heading) was clicked, with its anchor. */
export function Markdown({ text, onAnchor }: { text: string; onAnchor?: (id: string) => void }) {
  return <>{render(parseBlocks(text), { onAnchor })}</>;
}
