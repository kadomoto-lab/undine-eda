// The review of a changeset's dependency operations (docs/design/packages.md, Changesets and evidence): per operation
// the lock diff and project.json's, the licence and the download size, the update report (packages changed, their
// cells, the project's cells that use them), the package's code blocks and RTL files with what the trust rule refuses,
// the trust note, and "unchecked" until a run in the changeset read the package. An agent's operation waiting for a
// fetch has its Fetch button here. Everything that came from a package is shown as text (the server took control
// characters out and cut it): data written by others.
import { AlertTriangle, Download, RefreshCw, ShieldCheck } from "lucide-react";
import type { DepRefresh, DepRenames, DepReviewCell, DepReviewCode, DepReviewPackage, DepReviewRow, DepSpecResult, PendingDep } from "../api";
import { sizeText } from "../FetchConfirmDialog";
import { t, useI18n } from "../i18n";
import { symRef } from "../cellpath";
import { DepDiffView } from "./gitViews";

const STATES = new Set(["installed", "needs_fetch", "cancelled"]);
const KINDS = ["control", "control_line", "include", "lib", "file", "tcl", "unparsed"] as const;
const blockKind = (k: string): (typeof KINDS)[number] | "other" =>
  (KINDS as readonly string[]).includes(k) ? k as (typeof KINDS)[number] : "other";

function rowState(r: DepReviewRow): string {
  if (r.outcome) return t(`review:deps.outcome.${r.outcome}`);
  return t(`review:deps.state.${STATES.has(r.state) ? r.state : "installed"}`);
}

function rowTitle(r: DepReviewRow): string {
  if (r.action === "pdk_set") return t("review:deps.pdk", { from: r.pdk?.[0] ?? "—", to: r.pdk?.[1] ?? "—" });
  const action = r.action ?? "update";
  return t("review:deps.row", { action: t(`review:deps.action.${action}`), name: r.name ?? "" });
}

function PackageReport({ p }: { p: DepReviewPackage }) {
  useI18n();
  const name = p.package ?? p.names[0] ?? "";
  const ch = p.changed;
  return (
    <div className="deppkg" data-testid="dep-package">
      <div className="small">
        <b className="mono">{name}</b>{" "}
        {p.do === "add" ? t("review:deps.pkg.added", { to: p.to ?? "" })
          : p.do === "del" ? t("review:deps.pkg.removed", { from: p.from ?? "" })
          : t("review:deps.pkg.moved", { from: p.from ?? "", to: p.to ?? "" })}
        {p.names.length > 1 && <span className="dim"> · {t("review:deps.pkg.names", { names: p.names.join(", ") })}</span>}
      </div>
      {p.do !== "del" && (
        <div className="small">{p.license ?? t("review:pending.licenseUnknown")}
          {" · "}{p.size !== null && p.size !== undefined ? t(p.size_from === "index" ? "review:deps.sizeDownload"
            : "review:deps.sizeFiles", { size: sizeText(p.size) }) : t("review:pending.sizeUnknown")}
          {!!p.license_files?.length && <span className="dim"> · {p.license_files.join(", ")}</span>}</div>
      )}
      {ch ? (
        <div className="small dim">{t("review:deps.files", {
          added: ch.added.length + (ch.added_more ?? 0), removed: ch.removed.length + (ch.removed_more ?? 0),
          modified: ch.modified.length + (ch.modified_more ?? 0) })}</div>
      ) : <div className="small dim">{t("review:deps.filesUnknown")}</div>}
      {!!p.cells?.length && (
        <ul className="depcells small">
          {p.cells.map((c) => <CellRow key={c.cell} c={c} />)}
          {!!p.cells_more && <li className="dim">{t("review:deps.more", { count: p.cells_more })}</li>}
        </ul>
      )}
      {(["from", "to"] as const).map((side) => {
        const st = p.specs_state?.[side];
        const version = side === "from" ? p.from : p.to;
        if (st === "not_in_store") return <div key={side} className="small dim" data-testid="dep-specs-state">{t("review:deps.specs.notInStore", { version: version ?? "" })}</div>;
        if (st?.startsWith("invalid")) return <div key={side} className="small warn" data-testid="dep-specs-state">{t("review:deps.specs.invalid", { version: version ?? "", why: st })}</div>;
        return null;
      })}
      {p.specs_note && <div className="small dim">{p.specs_note}</div>}
    </div>
  );
}

const specText = (r: DepSpecResult | null): string =>
  r ? [r.status, r.value].filter((x) => x !== null && x !== undefined).join(" ") || "—" : "—";

/** A cell of the update report: what changed (a renamed one's views compared with the old name's files), a symbol's
 * pins, the publisher's spec results that moved, and the project's schematics that place it. */
function CellRow({ c }: { c: DepReviewCell }) {
  useI18n();
  const pins = c.symbol ? [
    ...c.symbol.added.map((x) => `+${x}`), ...c.symbol.removed.map((x) => `−${x}`),
    ...c.symbol.moved.map((x) => t("review:deps.cell.moved", { pin: x })),
    ...c.symbol.dir.map((d) => `${d.pin} ${d.from}→${d.to}`)] : [];
  return (
    <li className={`fx fx-${c.do === "renamed" ? "mod" : c.do}`} data-testid="dep-cell">
      <span className="mono">{c.cell}</span>{" "}
      {c.do === "renamed" ? t("review:deps.cell.renamed", { from: c.from ?? "" }) : t(`review:deps.cell.${c.do}`)}
      {(c.do === "mod" || c.do === "renamed") && !!c.views.length && <> · {t("review:deps.cell.views", { views: c.views.join(", ") })}</>}
      {c.do === "renamed" && !c.views.length && <span className="dim"> · {t("review:deps.cell.pureRename")}</span>}
      {!!pins.length && <> · <span className="mono">{t("review:deps.cell.pins", { pins: pins.join(", ") })}</span></>}
      {c.layout?.changed === null && <span className="dim" title={c.layout.why}> · {t("review:deps.cell.layoutNotCompared")}</span>}
      {c.exported === false && <span className="dim"> · {t("review:deps.cell.internal")}</span>}
      {!!c.placed_by?.length && <div className="dim">{t("review:deps.cell.placedBy", { cells: c.placed_by.join(", ") })}
        {!!c.placed_by_more && <> {t("review:deps.more", { count: c.placed_by_more })}</>}</div>}
      {(c.specs ?? []).map((sp) => (
        <div key={sp.id} className="mono" data-testid="dep-spec">{t("review:deps.cell.spec", { id: sp.id, from: specText(sp.from), to: specText(sp.to) })}</div>
      ))}
    </li>
  );
}

/** The working copy's references to cells its dependencies renamed, and the button that rewrites them there. */
export function DepRenamesView({ r, open, busy, onRewrite }: {
  r: DepRenames; open: boolean; busy: boolean; onRewrite: () => void;
}) {
  useI18n();
  const n = r.refs.length + (r.refs_more ?? 0);
  if (!n && !r.unknown.length && !r.other.length && !r.error) return null;
  return (
    <div className="deprenames" data-testid="dep-renames">
      <div className="row">
        <span className="small grow">{t("review:deps.renames.title", { count: n })}</span>
        {open && n > 0 && <button className="ghost" disabled={busy} title={t("review:deps.renames.rewriteHint")} onClick={onRewrite}
          data-testid="dep-rewrite"><RefreshCw size={13} /> {t("review:deps.renames.rewrite", { count: n })}</button>}
      </div>
      {r.error && <div className="small warn">{r.error}</div>}
      {r.refs.map((x, i) => (
        <div key={`${x.lib}/${x.cell}/${x.instance}/${i}`} className={`small mono${x.pins_differ ? " warn" : ""}`}>
          {x.lib}/{x.cell} {x.instance}: {`${symRef(x.dep, x.from)} → ${symRef(x.dep, x.to)}`}
          {x.pins_differ && <> · {t("review:deps.renames.pinsDiffer", { pins: x.pins ?? "" })}</>}
        </div>
      ))}
      {!!r.refs_more && <div className="small dim">{t("review:deps.more", { count: r.refs_more })}</div>}
      {r.unknown.map((u) => <div key={`${u.dep}/${u.from}`} className="small warn">{`${symRef(u.dep, u.from)} → ${u.to}`}: {u.why}</div>)}
      {r.other.map((o, i) => <div key={`o${i}`} className="small dim">{o.lib}/{o.cell} ({o.where}): {o.text}</div>)}
    </div>
  );
}

/** An update's layout copies of the old version: those kept as they were first, with why (the person's to look at),
 * then those refreshed, with the cells above them whose checks run again. */
function LayoutCopies({ f }: { f: DepRefresh }) {
  useI18n();
  if (!f.copies.length && !f.failed.length && !f.skipped) return null;
  return (
    <div className="small" data-testid="dep-copies">
      <div className="dim">{t("review:deps.copies")}</div>
      {f.copies.map((c) => (
        <div key={`${c.lib}/${c.cell}`} className={c.do === "kept" ? "warn" : undefined}>
          <span className="mono">{c.lib}/{c.cell}</span>{" "}
          {c.do === "kept" ? t("review:deps.copyKept") : t("review:deps.copyRefreshed", { to: c.to })}
          {c.text && <div className="dim">{c.text}</div>}
          {!!c.placed_by?.length && <div className="dim">{t("review:deps.copyPlacedBy", { cells: c.placed_by.join(", ") })}</div>}
          {!!c.added?.length && <div className="dim">{t("review:deps.copyAdded", { cells: c.added.join(", ") })}</div>}
        </div>
      ))}
      {!!f.copies_more && <div className="dim">{t("review:deps.more", { count: f.copies_more })}</div>}
      {!!f.unused.length && <div className="dim">{t("review:deps.copiesUnused", { cells: f.unused.map((u) => `${u.lib}/${u.cell}`).join(", ") })}</div>}
      {f.failed.map((x, i) => <div key={i} className="warn">{t("review:deps.copiesFailed", { text: `${x.lib ? `${x.lib}: ` : ""}${x.error}` })}</div>)}
      {f.skipped && <div className="warn">{f.skipped}</div>}
    </div>
  );
}

function CodeList({ c }: { c: DepReviewCode }) {
  useI18n();
  if (c.error) return <div className="small warn">{c.error}</div>;
  const blocks = c.blocks ?? [], rtl = c.rtl ?? [];
  const total = (c.blocks_total ?? 0) + (c.rtl_total ?? 0);
  return (
    <div className="depcode" data-testid="dep-code">
      <div className="small">
        <span className="mono">{c.key ?? c.name}</span>{" · "}
        <span className={c.trusted ? "okc" : (c.blocks_refused || c.rtl_refused) ? "warn" : "dim"}>
          {c.trusted ? <><ShieldCheck size={12} /> {t("review:deps.trust.trusted")}</>
            : c.replaced ? <span data-testid="dep-code-replaced">{t("review:deps.trust.replaced")}</span>
            : c.taken_back ? <span data-testid="dep-code-taken-back">{t("review:deps.trust.takenBack")}</span> : t("review:deps.trust.untrusted")}
        </span>
      </div>
      <div className="small">{t("review:deps.code.counts", { blocks: c.blocks_total ?? 0, blocksRefused: c.blocks_refused ?? 0,
        rtl: c.rtl_total ?? 0, rtlRefused: c.rtl_refused ?? 0 })}</div>
      {total > 0 && (
        <details>
          <summary className="small dim">{t("review:deps.code.show")}</summary>
          {blocks.map((b, i) => (
            <div key={`b${i}`} className={`small depblock ${b.refused ? "badc" : "dim"}`}>
              <span className="mono">{b.file}:{b.line}</span> {t(`review:deps.code.kind.${blockKind(b.kind)}`)}
              {b.commands?.length ? <> · <span className="mono">{b.commands.join(" ")}</span></> : null}
              {b.path && <> · <span className="mono">{b.path}</span></>}
              <div className="mono depquote">{b.text}</div>
            </div>
          ))}
          {blocks.length < (c.blocks_total ?? 0) && <div className="small dim">{t("review:deps.more", { count: (c.blocks_total ?? 0) - blocks.length })}</div>}
          {rtl.map((f) => (
            <div key={f.path} className={`small depblock ${f.refused ? "badc" : "dim"}`}>
              <span className="mono">{f.path}</span> {f.refused ? t("review:deps.code.rtlRefused") : t("review:deps.code.rtlClean")}
              {f.findings.map((x, i) => <div key={i} className="mono depquote">{x.line}: {x.text}</div>)}
              {!!f.findings_more && <div className="dim">{t("review:deps.more", { count: f.findings_more })}</div>}
            </div>
          ))}
          {rtl.length < (c.rtl_total ?? 0) && <div className="small dim">{t("review:deps.more", { count: (c.rtl_total ?? 0) - rtl.length })}</div>}
        </details>
      )}
    </div>
  );
}

/** One dependency operation of the review. `pending`: its operation waiting for a person's fetch (the Fetch button). */
function DepRow({ r, pending, onFetch, busy, status }: {
  r: DepReviewRow; pending?: PendingDep; onFetch: (p: PendingDep) => void; busy: boolean; status: string;
}) {
  useI18n();
  const size = r.size !== null && r.size !== undefined ? t(r.size_from === "index" ? "review:deps.sizeDownload" : "review:deps.sizeFiles",
    { size: sizeText(r.size) }) : t("review:pending.sizeUnknown");
  const inactive = r.state === "cancelled" || !!r.outcome;
  // more than one package (or fetch) comes with it: its licence and size above are its own; the total, and each
  // package's in its report
  const count = r.state === "installed" ? r.packages.filter((p) => p.do !== "del").length + (r.packages_more ?? 0)
    : (r.needs?.length ?? 0) + (r.needs_more ?? 0);
  // the named dependency did not move itself (only packages it needs did): no licence or size is its own
  const notOwn = r.own === false && count > 0;
  const several = count > 1 || notOwn;
  // not trusted in the project now (a run of their code is refused now); those trusted now that the change takes back
  // are said on their own line (an older server gives only `untrusted`)
  // the server says which apart (`untrusted_now` always there on an installed row); only an older server, without
  // it, leaves them to be told from `untrusted`
  const back = r.trust_taken_back ?? [];
  const nowKeys = r.untrusted_now ?? (r.untrusted ?? []).filter((k) => !back.includes(k));
  const nowCount = r.untrusted_now ? (r.untrusted_now_count ?? r.untrusted_now.length) : nowKeys.length;
  return (
    <div className={`deprow${inactive ? " dim" : ""}`} data-testid="dep-row">
      <div className="row">
        <b className="mono grow">{rowTitle(r)}</b>
        <span className="chip">{rowState(r)}</span>
        {r.checked === false && !inactive && <span className="chip warn" title={t("review:deps.uncheckedHint")} data-testid="dep-unchecked">
          <AlertTriangle size={11} /> {t("review:deps.unchecked")}</span>}
        {r.checked === null && r.replaced_by != null && <span className="chip" title={t("review:deps.replacedHint")}
          data-testid="dep-replaced">{t("review:deps.replaced")}</span>}
        {r.checked === true && <span className="chip okc" title={r.checked_by ? t("review:deps.checkedBy", {
          job: r.checked_by.job, cell: r.checked_by.lib && r.checked_by.cell ? `${r.checked_by.lib}/${r.checked_by.cell}` : "—" }) : undefined}>
          {t("review:deps.checked")}</span>}
      </div>
      {r.action !== "pdk_set" && r.action !== "remove" && (
        <div className="small">{notOwn ? <span data-testid="dep-not-own">{t(r.state === "installed" ? "review:deps.notOwn" : "review:deps.notOwnFetch")}</span>
          : <>{r.license ?? t("review:pending.licenseUnknown")} · {size}</>}
          {several && <span data-testid="dep-total"> · {r.size_total !== null && r.size_total !== undefined
            ? t("review:deps.sizeTotal", { size: sizeText(r.size_total), count: count })
            : t("review:deps.sizeTotalUnknown", { count })}</span>}
        </div>
      )}
      {r.reason && <div className="opreason">“{r.reason}” <span className="dim">— {r.actor}{r.fetched_by ? ` · ${t("review:deps.fetchedBy", { who: r.fetched_by })}` : ""}</span></div>}
      {r.review_error && <div className="small warn">{r.review_error}</div>}
      {r.review_state === "pending" && <div className="small dim" data-testid="dep-pending-review">{t("review:deps.reviewPending")}</div>}
      {r.state === "needs_fetch" && (
        <div className="row">
          <div className="grow">
            {(r.needs ?? []).map((f) => (
              <div key={`${f.url} ${f.rev ?? f.commit ?? ""}`} className="small" data-testid="dep-need">
                <span className="mono">{f.url}{f.package && f.version ? ` (${f.package} ${f.version})` : ""}</span>
                {" · "}{f.size !== null ? t("review:deps.sizeDownload", { size: sizeText(f.size) }) : t("review:pending.sizeUnknown")}
                {" · "}{f.license ?? t("review:pending.licenseUnknown")}
              </div>
            ))}
            {!!r.needs_more && <div className="small dim">{t("review:deps.more", { count: r.needs_more })}</div>}
            <div className="small dim">{t("review:deps.notFetched")}</div>
          </div>
          {pending && <button className="ghost" disabled={busy} title={t("review:pending.fetchHint")}
            onClick={() => onFetch(pending)}><Download size={13} /> {t("review:pending.fetch")}</button>}
        </div>
      )}
      {!!r.lock.changes.length && <><div className="small dim">{t("review:deps.lockDiff")}</div><DepDiffView diff={r.lock} /></>}
      {r.lock.error && <DepDiffView diff={r.lock} />}
      {(!!r.project.changes.length || r.project.error) && (
        <details><summary className="small dim">{t("review:deps.projectDiff", { count: r.project.changes.length })}</summary><DepDiffView diff={r.project} /></details>
      )}
      {!!r.packages.length && r.action !== "add" && <div className="small dim">{t("review:deps.report")}</div>}
      {r.packages.map((p) => <PackageReport key={`${p.package}|${p.names.join(",")}`} p={p} />)}
      {!!r.packages_more && <div className="small dim">{t("review:deps.more", { count: r.packages_more })}</div>}
      {!!r.used_by.length && (
        <div className="small">
          <div className="dim">{t(r.action === "remove" ? "review:deps.usedByRemoved" : "review:deps.usedBy")}</div>
          {r.used_by.map((u) => <div key={u} className="mono">{u}</div>)}
          {!!r.used_by_more && <div className="dim">{t("review:deps.more", { count: r.used_by_more })}</div>}
        </div>
      )}
      {r.refresh && <LayoutCopies f={r.refresh} />}
      {!!r.code?.length && <>
        <div className="small dim">{t("review:deps.code.title")}</div>
        {r.code.map((c) => <CodeList key={c.name} c={c} />)}
        {!!r.code_more && <div className="small dim">{t("review:deps.codeMore", { count: r.code_more })}</div>}
      </>}
      {!!r.trust_taken_back?.length && <div className="small warn" data-testid="dep-taken-back">
        {t("review:deps.trustTakenBack", { keys: r.trust_taken_back.join(", ") })}</div>}
      {r.trust_unknown && <div className="small warn">{t("review:deps.trustUnknown")}</div>}
      {!!r.trust_replaced?.length && <div className="small dim" data-testid="dep-trust-replaced">
        {t("review:deps.trustReplaced", { keys: r.trust_replaced.join(", ") })}</div>}
      {!!nowKeys.length && <div className="small warn" data-testid="dep-untrusted">
        {t("review:deps.untrustedKeys", { count: nowCount, keys: nowKeys.join(", ") })}</div>}
      {/* the keys it takes out of project.json's trusted: while open the adopt will take them back (said above for a
          version trusted today); once adopted, taken back */}
      {!!r.trust_drop.length && (status === "open" || status === "applied") && <div className="small warn" data-testid="dep-trust-drop">
        {t(status === "open" ? "review:deps.trustDropOpen" : "review:deps.trustDrop", { keys: r.trust_drop.join(", ") })}</div>}
    </div>
  );
}

/** The Dependencies section of a changeset's review: one row per dependency operation in effect, oldest first. */
export function DepReview({ rows, pending, open, busy, onFetch, status, renames, onRewrite }: {
  rows: DepReviewRow[]; pending: PendingDep[]; open: boolean; busy: boolean; onFetch: (p: PendingDep) => void;
  status?: string; renames?: DepRenames; onRewrite?: () => void;
}) {
  useI18n();
  if (!rows.length) return null;
  const byOp = new Map(pending.map((p) => [p.op_id, p]));
  return (
    <div className="depreview" data-testid="dep-review">
      <div className="section">{t("review:deps.title")}</div>
      <div className="small dim">{t("review:deps.note")}</div>
      {rows.map((r) => <DepRow key={`${r.gseq}|${r.op_id ?? ""}|${r.name ?? ""}`} r={r} status={status ?? (open ? "open" : "closed")}
        pending={open && r.op_id ? byOp.get(r.op_id) : undefined} onFetch={onFetch} busy={busy} />)}
      {renames && <DepRenamesView r={renames} open={open && !!onRewrite} busy={busy} onRewrite={() => onRewrite?.()} />}
    </div>
  );
}
