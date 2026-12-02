// A library's README.md (libs/<lib>/README.md): its design rationale in prose, rendered (markdown.tsx: safe, a
// dependency's README is another author's text). A project library's can be edited as text; the save names the version
// it was edited from, so a README that changed meanwhile (an agent, git) is refused rather than overwritten.
import { useCallback, useEffect, useRef, useState } from "react";
import { BookOpen, Pencil, Redo2, Save, Undo2, X } from "lucide-react";
import { api, ApiError, type ReadmeInfo } from "../api";
import { apiErrorText, joinText, msg, resolveText, t, useI18n, type UiText } from "../i18n";
import { Markdown } from "../markdown";

export const README = "README.md";

export function ReadmeView({ project, lib, readonly, onDirty, onSaved, toast }: {
  project: string; lib: string; readonly: boolean;
  onDirty: (dirty: boolean) => void; onSaved: () => void; toast: (m: UiText, k?: "error" | "info") => void;
}) {
  useI18n();
  const [info, setInfo] = useState<ReadmeInfo | null>(null);
  const [missing, setMissing] = useState(false);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const [conflict, setConflict] = useState<UiText | null>(null);
  const [saving, setSaving] = useState(false);
  const [stacks, setStacks] = useState({ undo: false, redo: false });   // the library log's undo / redo of the README
  const body = useRef<HTMLDivElement>(null);
  const ro = readonly || !!info?.readonly;
  const template = `# ${lib}\n\n`;
  const original = info?.text ?? template;

  const load = useCallback(async () => {
    try {
      const r = await api.readme(project, lib);
      setInfo(r); setMissing(false); setText(r.text); setStacks(r.undo ?? { undo: false, redo: false });
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) { setInfo(null); setMissing(true); setText(`# ${lib}\n\n`); }
      else toast(apiErrorText(e), "error");
    }
  }, [project, lib, toast]);
  useEffect(() => { void load(); }, [load]);
  // a writable library without one: straight to writing it
  useEffect(() => { if (missing && !readonly) setEditing(true); }, [missing, readonly]);

  const dirty = editing && text !== original;
  useEffect(() => onDirty(dirty), [dirty]); // eslint-disable-line

  const save = async () => {
    if (ro || saving) return;
    if (!dirty && !missing) { toast(msg("readme:unchanged"), "info"); return; }
    setSaving(true);
    try {
      const r = await api.readmeSave(project, lib, { text, base: info?.sha ?? null, reason: null });
      setConflict(null); setStacks(r.undo ?? { undo: true, redo: false });
      if (r.sha === null) {                           // an empty text deletes the file: no README, as the tree shows
        setInfo(null); setMissing(true); setText(template);
        toast(msg("readme:deleted"), "info");
      } else {
        setInfo({ ...r, sha: r.sha }); setMissing(false); setText(r.text); setEditing(false);
        toast(msg("readme:saved"), "info");
      }
      onSaved();
    } catch (e) {
      // changed meanwhile: the edit stays here until the person loads the current version
      if (e instanceof ApiError && e.status === 409) setConflict(joinText([msg("readme:conflict"), apiErrorText(e)]));
      else toast(apiErrorText(e), "error");
    } finally { setSaving(false); }
  };
  const step = async (op: "undo" | "redo") => {
    try {
      const r = await api.readmeStep(project, lib, op);
      setStacks(r.undo ?? { undo: false, redo: false }); setConflict(null);
      if (r.sha === null) { setInfo(null); setMissing(true); setText(template); }   // undone back to no README
      else { setInfo({ ...r, sha: r.sha }); setMissing(false); setText(r.text); setEditing(false); }
      onSaved();
    } catch (e) { toast(apiErrorText(e), "error"); }
  };
  const cancel = () => { setText(original); setConflict(null); if (!missing) setEditing(false); };
  const reload = async () => { setConflict(null); await load(); };
  // an in-page link (#heading) scrolls to its heading in this README, not the app's own routes
  const toAnchor = (id: string) => {
    const h = [...body.current?.querySelectorAll<HTMLElement>("[data-anchor]") ?? []].find((x) => x.dataset.anchor === id);
    h?.scrollIntoView({ block: "start" });
  };

  return (
    <div className="editor readmeview">
      <div className="rtlmain">
        <div className="rtltoolbar">
          <BookOpen size={14} className="dim" />
          <span className="mono"><span className="dim">{lib}/</span>{README}</span>
          {dirty && <span className="tag warn">{t("readme:unsaved")}</span>}
          <span className="grow" />
          {!ro && (<>
            <button className="icon" title={t("readme:undo")} disabled={dirty || !stacks.undo} onClick={() => void step("undo")}><Undo2 size={14} /></button>
            <button className="icon" title={t("readme:redo")} disabled={dirty || !stacks.redo} onClick={() => void step("redo")}><Redo2 size={14} /></button>
          </>)}
          {!ro && !editing && <button className="ghost small" onClick={() => { setText(original); setEditing(true); }}><Pencil size={13} /> {t("readme:edit")}</button>}
          {!ro && editing && (
            <>
              {!missing && <button className="ghost small" onClick={cancel}><X size={13} /> {t("readme:cancel")}</button>}
              <button className="ghost small" disabled={saving} onClick={() => void save()}><Save size={13} /> {t("readme:save")}</button>
            </>
          )}
        </div>
        {ro && <div className="note readmenote">{t("readme:readOnly")}</div>}
        {missing && (ro ? <div className="note readmenote">{t("readme:none")}</div> : <div className="note readmenote">{t("readme:creating")}</div>)}
        {conflict && (
          <div className="note err readmenote stale" role="alert">
            <span className="grow" style={{ whiteSpace: "pre-line" }}>{resolveText(conflict)}</span>
            <button className="ghost" onClick={() => void reload()}>{t("readme:reload")}</button>
          </div>
        )}
        {editing && !ro ? (
          <textarea className="txt readmetext mono" value={text} spellCheck={false} aria-label={t("readme:textLabel", { lib })}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); void save(); } }} />
        ) : (
          <div className="mdbody" ref={body}>{info && <Markdown text={info.text} onAnchor={toAnchor} />}</div>
        )}
      </div>
    </div>
  );
}
