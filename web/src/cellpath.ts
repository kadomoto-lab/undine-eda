// Where a cell's files are in a library, read the way the server writes them (server/undine/store/cellpath.py, which
// this mirrors): one folder per cell, `<lib>/<cell>/<cell><suffix>`, the folder's name and each view file's stem being
// the cell name %-encoded (`encodeCell`). Schematics place a project's or a dependency's cell as
// `C {<lib>/<cell>/<cell>.sym}` (`symRef`, `parseRef`); PDK and device references (`sky130_fd_pr/nfet_01v8.sym`,
// `devices/ipin.sym`) keep their flat form and are no cell-folder references.

/** The suffixes of a cell's view files, compound ones first. */
export const VIEW_SUFFIXES = [".netlist.yaml", ".intent.yaml", ".sch", ".sym", ".oas", ".sv", ".v"] as const;

const SAFE = /^[A-Za-z0-9_.+$-]+$/;
// the characters Python's urllib.parse.quote(cell, safe="+$") leaves as they are
const KEEP = /[A-Za-z0-9_.~+$-]/;

/** The folder name and file stem of a cell: itself when made of [A-Za-z0-9_.+$-] and not starting with a dot, else
 * %-quoted byte by byte (UTF-8, upper-case hex) like the server's `encode`; a leading dot becomes %2E. */
export function encodeCell(cell: string): string {
  if (!cell) throw new Error("a cell name is empty");
  let name = cell;
  if (!SAFE.test(cell)) {
    name = "";
    for (const ch of cell) {
      if (KEEP.test(ch)) { name += ch; continue; }
      for (const b of new TextEncoder().encode(ch)) name += "%" + b.toString(16).toUpperCase().padStart(2, "0");
    }
  }
  return name.startsWith(".") ? "%2E" + name.slice(1) : name;
}

/** The cell name of a folder name or file stem; null when it does not decode (a broken %-escape). */
export function decodeCell(name: string): string | null {
  try { return decodeURIComponent(name); } catch { return null; }
}

/** Whether a folder name is the encoding of the cell it decodes to (another spelling is no cell folder). */
export function isCanonical(name: string): boolean {
  if (!name) return false;
  const cell = decodeCell(name);
  if (!cell) return false;
  try { return encodeCell(cell) === name; } catch { return false; }
}

/** The path of a cell's view relative to its library: '<cell>/<cell><suffix>'. */
export function cellRel(cell: string, suffix: string): string {
  const e = encodeCell(cell);
  return `${e}/${e}${suffix}`;
}

/** [cell, suffix] of a path relative to a library when it is a view file of a cell folder, '<cell>/<cell><suffix>';
 * null for anything else (a file at the library's top, a deeper file, another file in a cell folder, a hidden or
 * non-canonical folder). */
export function cellOf(relpath: string, suffixes: readonly string[] = VIEW_SUFFIXES): [string, string] | null {
  const parts = relpath.split("/");
  if (parts.length !== 2) return null;
  const [folder, name] = parts;
  if (!folder || folder.startsWith(".") || !name.startsWith(folder)) return null;
  const suffix = name.slice(folder.length);
  if (!suffixes.includes(suffix) || !isCanonical(folder)) return null;
  return [decodeCell(folder)!, suffix];
}

/** The reference a schematic places a library's cell with: 'lib/cell/cell.sym'. */
export function symRef(lib: string, cell: string): string {
  const e = encodeCell(cell);
  return `${lib}/${e}/${e}.sym`;
}

/** {lib, cell} of a cell-folder reference: '.../<lib>/<cell>/<cell>.sym' gives its library, '../<cell>/<cell>.sym' a
 * null library (the placing schematic's own). null for anything else: a flat or PDK reference
 * ('sky130_fd_pr/nfet_01v8.sym', 'devices/ipin.sym', 'inv.sym'), and a two-part '<x>/<x>.sym' (or './'), which is no
 * cell from a schematic in its folder and, under the libraries' parent, library x's flat cell x (server cellpath.py). */
export function parseRef(ref: string, suffixes: readonly string[] = [".sym"]): { lib: string | null; cell: string } | null {
  const parts = ref.split("/").filter((p) => p !== "" && p !== ".");
  if (parts.length < 2) return null;
  const cs = cellOf(`${parts[parts.length - 2]}/${parts[parts.length - 1]}`, suffixes);
  if (!cs) return null;
  if (parts.length === 2) return null;
  const lib = parts[parts.length - 3];
  return { lib: lib === ".." ? null : lib, cell: cs[0] };
}
