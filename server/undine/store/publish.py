"""Publishing to an index (docs/design/packages.md, Publishing; decision 25): `pkg publish` adds a version's line,
`pkg yank` marks one yanked (or not), each as a commit on a new branch of the index pushed for a pull request.
Nothing is pushed to the package's own repository.

    prepare_publish(src, ...)    every read and check, in order, before anything is written: the tag the repository
                                 serves, the tree fetched from it, the index (fetched again, its commit pinned: every
                                 later read is of that commit), the version not listed and the name rule, where the
                                 report is served (the release, not a draft), where the branch is pushed and what is
                                 there already; only then a passing check report for this tree (pkg check run again
                                 when the default report is missing or for another commit or tree), the asset's bytes,
                                 the branch commit (made in a temporary repository), an open pull request; returns a
                                 Plan of the writes
    prepare_yank(name, vers, ...)  the same for the yanked line (index.yank_rewrite)
    carry_out(plan, confirm, ...)  the writes in order, each asked first (confirm); dry_run runs none

The writes, each a Write with the exact command shown: the check report as an asset of the tag's GitHub release
(`gh release create` when the tag has no release yet, else `gh release upload`), a fork of the index
(`gh repo fork`) when the person may not push to it, `git push` of the branch, `gh pr create`. A read that refuses
comes before the first write, so a refusal changes nothing anywhere; a write declined stops there, saying what ran
before it. Re-running is safe: a report the URL serves already is not uploaded again (an asset with other bytes is
never replaced: some index's line may link it), a branch that changes only the package file, to the same bytes, is
not pushed again, a branch already merged (every commit of it in the index) is replaced with a lease, and an open
pull request of the same owner for the branch is reported, not duplicated.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from undine.store import cas, checkreport, gitsrc, pkgsource
from undine.store import index as ix
from undine.store import manifest as mf
from undine.store.semver import Version

MAX_REPORT = checkreport.REPORT_MAX     # a report read from disk or from a URL: what a consumer reads too
GH_TIMEOUT = 120
WRITE_PERMISSIONS = ("ADMIN", "MAINTAIN", "WRITE")
_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_BRANCH = re.compile(r"^(?!-)(?!.*\.\.)[\w./-]+$")
SERVE_WAIT = 60.0                       # seconds an uploaded asset may take to be served anonymously
_sleep = time.sleep                     # tests replace it
_clock = time.monotonic                 # tests replace it


class PublishError(Exception):
    """Refused, saying why and what to do."""


class Declined(PublishError):
    """A person said no to a write (or could not be asked); what ran before it is said."""


# ------------------------------------------------------------------ GitHub, gh and https


@dataclass(frozen=True)
class GitHub:
    owner: str
    repo: str

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}"

    def git_url(self, ssh: bool) -> str:
        return f"git@github.com:{self.slug}.git" if ssh else f"https://github.com/{self.slug}.git"


def github(url: str | None) -> GitHub | None:
    """The GitHub repository a git URL names (https, ssh:// or git@github.com:owner/repo), None for another host or
    a path that is not owner/repo."""
    if not isinstance(url, str) or gitsrc.remote_host(url) != "github.com":
        return None
    path = urllib.parse.urlsplit(url).path if "://" in url else url.split(":", 1)[1]
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    if len(parts) != 2 or not all(_PART.match(p) and p not in (".", "..") for p in parts):
        return None
    return GitHub(*parts)


def _ssh(url: str) -> bool:
    return not url.lower().startswith(("https://", "http://"))


def asset_url(g: GitHub, tag: str) -> str:
    """Where GitHub serves the asset undine-check.json of release `tag`, to anyone (no login)."""
    return f"https://github.com/{g.slug}/releases/download/{urllib.parse.quote(tag)}/{checkreport.FILE}"


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise PublishError(f"{req.full_url} redirects to {newurl}, which is not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_url(url: str, limit: int = MAX_REPORT, timeout: float = 30.0) -> bytes | None:
    """The bytes an anonymous https GET of `url` gives (no login, no credentials, redirects followed only to https),
    as a consumer or the index CI reads the report; None for HTTP 404 or 410. Refused (PublishError) for another
    scheme, another HTTP error, a network error, or more than `limit` bytes."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise PublishError(f"{url}: not an https URL")
    opener = urllib.request.build_opener(_HttpsOnly)
    req = urllib.request.Request(url, headers={"User-Agent": "undine-pkg-publish", "Accept": "*/*"})
    try:
        with opener.open(req, timeout=timeout) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return None
        raise PublishError(f"{url}: HTTP {e.code} {e.reason}") from None
    except (urllib.error.URLError, OSError) as e:
        raise PublishError(f"{url}: cannot be read ({getattr(e, 'reason', e)})") from None
    if len(data) > limit:
        raise PublishError(f"{url}: more than {limit} bytes: not a check report")
    return data


class Gh:
    """The gh executable, run without prompts, colour or update notices, outside any repository (each call names
    the repository the way its subcommand takes it)."""

    def __init__(self, exe: str):
        self.exe = exe

    def _call(self, args: tuple[str, ...]) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ("GH_REPO",)}
        env |= {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "GH_SPINNER_DISABLED": "1", "NO_COLOR": "1",
                "GH_PAGER": "cat"}
        try:
            return subprocess.run([self.exe, *args], env=env, capture_output=True, text=True, timeout=GH_TIMEOUT,
                                  cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise PublishError(f"gh {' '.join(args[:2])} took longer than {GH_TIMEOUT} s") from None
        except OSError as e:
            raise PublishError(f"gh cannot be run ({e})") from None

    @staticmethod
    def _why(p: subprocess.CompletedProcess) -> str:
        lines = [x for x in (p.stderr or "").strip().splitlines() if x.strip()]
        return lines[-1].strip() if lines else f"exit code {p.returncode}"

    def run(self, *args: str) -> str:
        """gh's stdout; PublishError with its last line of complaint when it fails."""
        p = self._call(args)
        if p.returncode != 0:
            raise PublishError(f"gh {' '.join(args[:2])}: {self._why(p)}"
                               + (" (`gh auth login` logs gh in)" if "auth" in self._why(p).lower() else ""))
        return p.stdout

    def json(self, *args: str, missing: tuple[str, ...] = ()) -> object | None:
        """gh's --json output, parsed; None when gh fails saying one of `missing` (no such release or repository)."""
        p = self._call(args)
        if p.returncode != 0:
            if any(m.lower() in (p.stderr or "").lower() for m in missing):
                return None
            raise PublishError(f"gh {' '.join(args[:2])}: {self._why(p)}")
        try:
            return json.loads(p.stdout or "null")
        except ValueError:
            raise PublishError(f"gh {' '.join(args[:2])}: its output is not JSON") from None


def find_gh() -> Gh | None:
    """gh on PATH, None when it is not installed."""
    exe = shutil.which("gh")
    return Gh(exe) if exe else None


# ------------------------------------------------------------------ the writes and the plan


@dataclass
class Write:
    what: str                           # "upload the check report to release v1.0.0 of me/analog_ip"
    argv: list[str]                     # the command, shown exactly before it is asked
    done: str                           # said after it ran: "uploaded the check report"
    fn: Callable[[], str | None]        # runs it; a pull request's URL for gh pr create

    @property
    def command(self) -> str:
        return shlex.join(self.argv)


Confirm = Callable[[Write], bool]


@dataclass
class Plan:
    title: str                          # "analog_ip 1.0.0", "yank analog_ip 1.0.0", "unyank analog_ip 1.0.0"
    index_url: str
    nick: str
    rel: str                            # the package file in the index
    branch: str
    base: str                           # the index's default branch
    base_commit: str
    commit: str                         # the branch commit made here
    push_url: str
    body: str
    data: bytes                         # the package file as the branch has it
    rows: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    writes: list[Write] = field(default_factory=list)
    line: ix.Line | None = None         # the line appended (publish)
    check: dict | None = None
    pr_url: str | None = None           # an open pull request found, or the one opened
    compare_url: str | None = None      # where to open one by hand
    pushed: bool = False                # the branch is there already with this package file
    gh_pr: bool = False                 # gh opens the pull request


@dataclass
class Result:
    plan: Plan
    done: list[str]
    pr_url: str | None
    dry_run: bool


def _local(url: str) -> bool:
    return url.startswith(("/", "~", ".", "file:")) or re.match(r"^[A-Za-z]:[\\/]", url) is not None


_SCP_USER = re.compile(r"^([^@/:]+)@[^/:]+:")


def _userinfo(url: str) -> bool:
    """`url` carries a user or a password a public line must not: https://user:token@host/..., ssh://me@host/...,
    me@host:path. The `git` user without a password (git@github.com:..., ssh://git@host/...) is everyone's, not one."""
    if "://" in url:
        try:
            u = urllib.parse.urlsplit(url)
            user, password = u.username, u.password
        except ValueError:
            return "@" in url.split("://", 1)[1].split("/", 1)[0]
        return password is not None or user not in (None, "git")
    m = _SCP_USER.match(url)
    return m is not None and m.group(1) != "git"


def _unpublishable(url: str, index_url: str) -> str | None:
    """Why `url` cannot stand in a line of the index at `index_url`, else None: a local path (when the index is not
    one: its consumers are elsewhere) or a user or password (the line, the branch and the pull request are public)."""
    if _local(url) and not _local(index_url):
        return "is a local path"
    if _userinfo(url):
        return "holds a user or password"
    return None


def check_public(src, m, index_url: str, nick: str) -> None:
    """Refused (PublishError) when the line would carry a URL its readers cannot use or must not see:
    package.repository or a dependency's index (as the line writes it) that is a local path for a remote index, or
    that holds a user or password. Checked before anything is written, pkg check's report included."""
    where = f"{src.where}: {mf.MANIFEST}"
    for field_, url in [("package.repository", m.repository)] + [
            (f"dependencies.{local}.index", ix.url_of(d.index, src.prj.meta))
            for local, d in m.dependencies.items() if not isinstance(d, mf.GitDep) and d.index]:
        if url == index_url:                                # the line writes no index for this index's packages
            continue
        why = _unpublishable(url, index_url)
        if why is not None:
            raise PublishError(f"{where}: {field_} {why} ({checkreport.public_url(url, url)}): the line "
                               f"{nick} lists is public and its consumers fetch from it: give the public URL "
                               "(no user or password; a token goes in git's credential helper)")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ git in a temporary repository


def _git(work: Path, *args: str, input: bytes | None = None) -> str:
    return gitsrc._run(work, *args, input=input).decode("utf-8", "replace").strip()


def new_work(tmp: Path) -> Path:
    """A bare repository with no template (no hooks) in `tmp`, where the branch commit is made."""
    work = Path(tmp) / "index.git"
    gitsrc._run(None, "init", "-q", "--bare", "--template=", str(work))
    return work


def need_identity(work: Path) -> None:
    """Refused unless git has the person's own name and email (config or GIT_AUTHOR_* / GIT_COMMITTER_*): the index
    commit is theirs, and git would otherwise make one up from the host name."""
    for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        try:
            _git(work, "-c", "user.useConfigOnly=true", "var", who)
        except gitsrc.GitSourceError:
            raise PublishError("git has no user.name and user.email: set them (`git config --global user.name "
                               "\"Your Name\"`, `git config --global user.email you@example.org`): the index commit "
                               "is yours") from None


def default_branch(url: str) -> str:
    """The branch the repository's HEAD names (`git ls-remote --symref URL HEAD`)."""
    try:
        out = gitsrc._run(None, "ls-remote", "--symref", "--end-of-options", gitsrc._plain(url),
                          "HEAD").decode("utf-8", "replace")
    except gitsrc.GitSourceError as e:
        raise PublishError(f"{url}: cannot be read ({e})") from None
    for row in out.splitlines():
        if row.startswith("ref: ") and row.endswith("\tHEAD"):
            ref = row[5:-5].strip()
            if ref.startswith("refs/heads/") and _BRANCH.match(ref[11:]):
                return ref[11:]
    raise PublishError(f"{url}: its HEAD names no branch: a pull request needs the index's default branch")


def remote_branch(url: str, branch: str) -> str | None:
    """The commit `url` has at refs/heads/<branch>, None when it has no such branch."""
    try:
        out = gitsrc._run(None, "ls-remote", "--end-of-options", gitsrc._plain(url),
                          f"refs/heads/{branch}").decode("utf-8", "replace")
    except gitsrc.GitSourceError as e:
        raise PublishError(f"{url}: cannot be read ({e})") from None
    for row in out.splitlines():
        oid, _, ref = row.partition("\t")
        if ref.strip() == f"refs/heads/{branch}":
            return oid.strip()
    return None


BASE = "refs/undine/base"               # in the temporary repository: the index commit publish read
THERE = "refs/undine/there"             # the branch as the push target has it


def pin_base(work: Path, idx: ix.Index, commit: str) -> None:
    """refs/undine/base in `work` set to the index commit `commit` (the one update() returned), fetched from the index
    copy by its id: every later read (the package file, the branch's parent) is of that commit, whatever another
    process (a server resolving, `pkg index update`, pkg check) fetches into the copy meanwhile."""
    with ix._lock(idx.repo, shared=True):
        try:
            _git(work, "fetch", "-q", "--no-tags", "--end-of-options", str(idx.repo), f"+{commit}:{BASE}")
        except gitsrc.GitSourceError as e:
            raise PublishError(f"index {idx.url}: its commit {commit[:12]} cannot be read from the local copy ({e}): "
                               "run again") from None
    if _git(work, "rev-parse", "--verify", f"{BASE}^{{commit}}") != commit:
        raise PublishError(f"index {idx.url}: the local copy gave another commit than {commit[:12]}: run again")


def _blob(work: Path, ref: str, rel: str) -> bytes | None:
    try:
        return gitsrc._run(work, "cat-file", "blob", f"{ref}:{rel}")
    except gitsrc.GitSourceError:
        return None


def index_branch(work: Path, rel: str, data: bytes, branch: str, message: str) -> str:
    """The branch commit: the pinned index commit (pin_base) with `rel` set to `data`, committed in `work` as the
    person (user.useConfigOnly: git makes no identity up), by plumbing only: no checkout, no hook, no attribute or
    autocrlf, so the file is these bytes exactly."""
    _git(work, "read-tree", BASE)
    oid = _git(work, "hash-object", "-w", "--no-filters", "--stdin", input=data)
    _git(work, "update-index", "--add", "--cacheinfo", f"100644,{oid},{rel}")
    tree = _git(work, "write-tree")
    commit = _git(work, "-c", "user.useConfigOnly=true", "commit-tree", tree, "-p", BASE, "-m", message)
    _git(work, "update-ref", f"refs/heads/{branch}", commit)
    return commit


def _remote_file(work: Path, url: str, branch: str, rel: str) -> bytes | None:
    """`rel` on branch `branch` of `url`, fetched into `work` (at refs/undine/there); None when the branch has no
    such file."""
    try:
        _git(work, "fetch", "-q", "--no-tags", "--end-of-options", gitsrc._plain(url), f"+refs/heads/{branch}:{THERE}")
    except gitsrc.GitSourceError as e:
        raise PublishError(f"{url}: its branch {branch} cannot be fetched ({e})") from None
    return _blob(work, THERE, rel)


def _unstarted(url: str, why: str) -> bool:
    """Whether an index that update() refused is one nobody has started: its config.json missing or without a format,
    or a repository with no commit at all (ls-remote lists nothing). A network, login or size failure, or an index of
    a newer format, is not."""
    if " says format None," in why:
        return True
    try:
        return gitsrc._run(None, "ls-remote", "--end-of-options", gitsrc._plain(url)).strip() == b""
    except gitsrc.GitSourceError:
        return False


def _update(url: str, nick: str) -> tuple[ix.Index, str]:
    """The index's copy, fetched again, and its commit; refused with what an index needs first when nobody has
    started it, else as update() refuses."""
    idx = ix.Index(url)
    try:
        return idx, idx.update()
    except ix.IndexReadError as e:
        if not _unstarted(url, str(e)):
            raise
        raise PublishError(f"{e}: an index starts with a commit of config.json {{\"name\": \"{nick}\", \"format\": 1}}"
                           "; a new, empty index repository cannot be published to until its owner commits it") \
            from None


# ------------------------------------------------------------------ the check report


def _read_report(path: Path) -> bytes:
    try:
        size = path.stat().st_size
        if size > MAX_REPORT:
            raise PublishError(f"{path}: {size} bytes, more than {MAX_REPORT}: not a check report")
        return path.read_bytes()
    except OSError as e:
        raise PublishError(f"{path}: cannot be read ({e.strerror or e})") from None


def stale(path: Path, line: ix.Line) -> str | None:
    """Why the report at `path` is not one for `line`'s package, version, commit and tree (missing, not JSON, or
    another of them), from the report's own `package` field; None when it is for them (whether it passes is
    verify's)."""
    if not path.is_file():
        return f"no check report at {path}"
    try:
        rep = json.loads(_read_report(path).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return f"the check report {path} is not JSON"
    pkg = rep.get("package") if isinstance(rep, dict) and isinstance(rep.get("package"), dict) else {}
    want = {"name": line.name, "version": str(line.vers), "commit": line.commit, "tree": line.tree}
    other = [k for k, v in want.items() if pkg.get(k) != v]
    if other:
        return (f"the check report {path} is for {pkg.get('name')} {pkg.get('version')} at commit "
                f"{str(pkg.get('commit'))[:12]}, tree {pkg.get('tree')}, not this release's ({', '.join(other)} "
                "differ)")
    return None


def _report(src, line: ix.Line, check_file: Path | None, run_check: Callable[[], int],
            out: Callable[[str], None]) -> tuple[Path, bytes]:
    """The passing report for `line` (made without `check`): --check FILE as it is, else the default report, made
    again with pkg check when it is missing or for another commit or tree. A report for this tree that fails is
    refused, not made again: it would fail the same way."""
    default = checkreport.default_path(src)
    path = Path(check_file) if check_file is not None else default
    why = stale(path, line)
    if why is not None:
        if check_file is not None:
            raise PublishError(f"--check: {why}: run `python -m undine pkg check {src.where}` for this release, or "
                               f"leave --check out (publish then runs it for {default})")
        out(f"{why}: running pkg check")
        code = run_check()
        if code == 130:
            raise PublishError("pkg check was interrupted: nothing was published")
        why = stale(path, line)
        if why is not None:
            raise PublishError(f"pkg check wrote no report for this release ({why}): see what it said above")
    data = _read_report(path)
    problems = checkreport.verify(data, line, None)
    if problems:
        raise PublishError(f"{src.where}: the check report {path} does not pass for {line.label} at "
                           f"{line.commit[:12]} (tree {line.tree}): {'; '.join(problems)}: publish needs a passing "
                           "report for this tree (`pkg check` lists the problems)")
    return path, data


@dataclass
class _Where:
    """Where the line will link the report, read before pkg check runs (none of it needs the report's bytes)."""
    url: str
    check_url: bool                     # --check-url: served elsewhere, never uploaded
    got: bytes | None = None            # what the release asset's URL serves now (GitHub)
    g: GitHub | None = None
    create: bool = False                # the tag has no release yet


@dataclass
class _Served:
    check: dict
    write: Write | None = None          # the upload, or None: served already, or --check-url
    row: str = ""


def _where(m: mf.Manifest, tag: str, report_path: Path, check_url: str | None, gh: Gh | None) -> _Where:
    """Every refusal of where the report is served that needs no report: --check-url's form; else a repository on
    GitHub, what the asset's URL serves now, and, when it serves nothing, gh and a release that is not a draft and
    has no asset of that name it keeps from anonymous readers."""
    if check_url is not None:
        if (why := ix.check_problem({"url": check_url, "sha256": "0" * 64})) is not None:
            raise PublishError(f"--check-url: check {why}")
        return _Where(check_url, True)
    g = github(m.repository)
    if g is None:
        raise PublishError(f"the line links the report by an https URL, and {m.repository} is not on GitHub: upload "
                           f"the check report ({report_path}, which pkg check writes) where it is served over https "
                           "without a login, and give --check-url URL")
    url = asset_url(g, tag)
    got = fetch_url(url)
    if got is not None:
        return _Where(url, False, got, g)
    if gh is None:
        raise PublishError(f"{m.repository} is on GitHub, but gh is not installed: upload the check report "
                           f"({report_path}) as the asset {checkreport.FILE} of release {tag} yourself and give "
                           f"--check-url {url}, or install gh")
    rel = gh.json("release", "view", tag, "-R", g.slug, "--json", "isDraft,assets", missing=("not found",))
    if rel is None:
        return _Where(url, False, None, g, create=True)
    if not isinstance(rel, dict) or rel.get("isDraft"):
        raise PublishError(f"release {tag} of {g.slug} is a draft: publish it (consumers and the index CI read its "
                           "asset without a login), then run publish again")
    if any(isinstance(a, dict) and a.get("name") == checkreport.FILE for a in rel.get("assets") or []):
        raise PublishError(f"release {tag} of {g.slug} has an asset {checkreport.FILE}, but {url} does not serve it "
                           "(a private repository?): consumers and the index CI read it without a login")
    return _Where(url, False, None, g)


def _await_served(url: str) -> bytes | None:
    """What `url` serves anonymously once it serves anything, asked again with backoff (2, 4, 8, 15, 15... s) for
    up to SERVE_WAIT seconds: GitHub serves a just-uploaded release asset some seconds after gh returns. None when
    it still serves nothing (HTTP 404 or 410) then."""
    deadline = _clock() + SERVE_WAIT
    wait = 2.0
    while True:
        got = fetch_url(url)
        if got is not None:
            return got
        left = deadline - _clock()
        if left <= 0:
            return None
        _sleep(min(wait, left))
        wait = min(wait * 2, 15.0)


def _served(w: _Where, m: mf.Manifest, tag: str, path: Path, data: bytes, gh: Gh | None, tmp: Path) -> _Served:
    """The line's link to these bytes: --check-url, which must serve them already; else the release asset, served
    already or uploaded (a Write). An asset with other bytes is never replaced: a line in some index may link it by
    its SHA-256, and a published version is never fixed."""
    sha = _sha(data)
    check = {"url": w.url, "sha256": sha}
    if w.check_url:
        got = fetch_url(w.url)
        if got is None:
            raise PublishError(f"--check-url {w.url}: nothing there (HTTP 404): upload {path} (sha256 {sha}) there "
                               "first")
        if _sha(got) != sha:
            raise PublishError(f"--check-url {w.url} serves sha256 {_sha(got)}, the report {path} is {sha}: upload "
                               "this file there")
        return _Served(check, row=f"{w.url} (serves it)")
    g = w.g
    assert g is not None
    if w.got is not None:
        if _sha(w.got) == sha:
            return _Served(check, row=f"{w.url} (served already)")
        raise PublishError(f"release {tag} of {g.slug} has an asset {checkreport.FILE} already, of sha256 "
                           f"{_sha(w.got)}, not this report's ({sha}): an index line may link it, so it is never "
                           f"replaced: publish with the report it serves (download it and give --check FILE), give "
                           f"--check-url URL for this report hosted elsewhere, or, when no line links it, delete it "
                           f"(`gh release delete-asset {tag} {checkreport.FILE} -R {g.slug}`) and run publish again")
    assert gh is not None
    staged = Path(tmp) / "asset" / checkreport.FILE         # named as the asset, whatever --check named the file
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(data)
    if w.create:
        argv = ["gh", "release", "create", tag, str(staged), "-R", g.slug, "--verify-tag", "--title", tag,
                "--notes", f"Check report of {m.name} {m.version} (undine pkg check)"]
        what = f"create release {tag} of {g.slug} (the tag exists; no commit or tag is pushed) with the check report"
        done = f"created release {tag} of {g.slug} with the check report"
    else:
        argv = ["gh", "release", "upload", tag, str(staged), "-R", g.slug]      # never --clobber
        what = f"upload the check report to release {tag} of {g.slug}"
        done = f"uploaded the check report in release {tag} of {g.slug}"
    url = w.url

    def upload() -> None:
        gh.run(*argv[1:])
        got = _await_served(url)
        if got is None:
            raise PublishError(f"uploaded, but {url} does not serve it within {SERVE_WAIT:g} s (a private "
                               "repository?): consumers and the index CI read it without a login; when the "
                               "repository is public, run publish again in a minute (the asset stays uploaded)")
        if _sha(got) != sha:
            raise PublishError(f"uploaded, but {url} serves sha256 {_sha(got)}, not this report's ({sha}): look at "
                               f"the assets of release {tag} of {g.slug}")
        return None
    return _Served(check, Write(what, argv, done, upload), f"{url} (to upload)")


# ------------------------------------------------------------------ where the branch goes


@dataclass
class _Target:
    push_url: str
    owner: str | None                   # the GitHub owner of the push repository, None when not on GitHub
    write: Write | None = None          # the fork, when it is to be made
    new_fork: bool = False


def _target(index_url: str, push_url: str | None, gh: Gh | None) -> _Target:
    """--push-url when given; on a GitHub index with gh, the index itself when the person may push to it (decision 25:
    the owner pushes directly), else their fork <login>/<repo> (made with gh repo fork, a Write, when it does not
    exist); otherwise the index URL."""
    gi = github(index_url)
    if push_url is not None:
        gitsrc._check_url(push_url)
        gp = github(push_url)
        return _Target(push_url, gp.owner if gp else None)
    if gi is None or gh is None:
        return _Target(index_url, gi.owner if gi else None)
    perm = gh.json("repo", "view", gi.slug, "--json", "viewerPermission")
    if isinstance(perm, dict) and perm.get("viewerPermission") in WRITE_PERMISSIONS:
        return _Target(index_url, gi.owner)
    login = gh.run("api", "user", "--jq", ".login").strip()
    if not _LOGIN.match(login):
        raise PublishError(f"gh api user gave {login!r}, not a GitHub login")
    fork_slug = f"{login}/{gi.repo}"
    url = GitHub(login, gi.repo).git_url(_ssh(index_url))

    def parent_of(view) -> str:
        p = view.get("parent") if isinstance(view, dict) else None
        owner = (p or {}).get("owner") or {}
        return f"{owner.get('login')}/{(p or {}).get('name')}" if p else ""

    def view():
        return gh.json("repo", "view", fork_slug, "--json", "parent,url", missing=("could not resolve", "not found"))
    have = view()
    if have is not None:
        if parent_of(have).lower() != gi.slug.lower():
            raise PublishError(f"{fork_slug} exists but is not a fork of {gi.slug}: give --push-url with your fork "
                               "of the index (or a repository you may push to)")
        return _Target(url, login)

    def fork() -> None:
        gh.run("repo", "fork", gi.slug, "--clone=false")
        for wait in (0, 2, 5, 10):                          # GitHub makes a fork asynchronously
            _sleep(wait)
            got = view()
            if got is not None:
                if parent_of(got).lower() != gi.slug.lower():
                    raise PublishError(f"gh made a fork that is not {fork_slug}: give --push-url with it")
                return None
        raise PublishError(f"gh repo fork ran, but {fork_slug} cannot be read yet: run publish again in a minute")
    w = Write(f"fork {gi.slug} to {fork_slug} (you may not push to the index)",
              ["gh", "repo", "fork", gi.slug, "--clone=false"], f"forked {gi.slug} to {fork_slug}", fork)
    return _Target(url, login, w, True)


@dataclass
class _There:
    """The branch as the push target has it, before anything is pushed."""
    commit: str | None = None           # None: no such branch
    merged: bool = False                # every commit of it is in the index commit read: replaced, with a lease
    file: bytes | None = None           # the package file on it (when not merged)


def _branch_there(work: Path, target: _Target, branch: str, rel: str) -> _There:
    """What the push target has at `branch`, read against the pinned index commit: nothing; a branch already merged
    (its commit an ancestor of the index's: a merged pull request's head branch left in place, which a new push
    replaces, losing nothing); or a branch whose changes from the index are to `rel` only. Refused for a branch that
    changes anything else, or has no history in common with the index."""
    if target.new_fork:
        return _There()
    if remote_branch(target.push_url, branch) is None:
        return _There()
    _remote_file(work, target.push_url, branch, rel)
    there = _git(work, "rev-parse", "--verify", f"{THERE}^{{commit}}")
    try:
        _git(work, "merge-base", "--is-ancestor", THERE, BASE)
        return _There(there, merged=True)
    except gitsrc.GitSourceError:
        pass
    try:
        mb = _git(work, "merge-base", BASE, THERE)
    except gitsrc.GitSourceError:
        mb = ""
    if not mb:
        raise PublishError(f"{target.push_url} has a branch {branch} already, with no history in common with the "
                           "index: delete it, then run again")
    changed = [x for x in _git(work, "diff", "--no-renames", "--name-only", mb, THERE).splitlines() if x]
    if changed != [rel]:
        what = ", ".join(changed[:5]) + (f" and {len(changed) - 5} more" if len(changed) > 5 else "")
        raise PublishError(f"{target.push_url} has a branch {branch} already, which changes {what or 'nothing'}, "
                           f"not only {rel}: it is not this command's; merge or close its pull request and delete the "
                           "branch, then run again")
    return _There(there, file=_blob(work, THERE, rel))


def _pushed(there: _There, target: _Target, branch: str, rel: str, data: bytes) -> bool:
    """Whether the push target has the branch with this package file already (a re-run); refused when it has the
    branch, not merged, with another one."""
    if there.commit is None or there.merged:
        return False
    if there.file == data:
        return True
    linked = ""
    if there.file is not None:
        with_check = [x for x in ix._lines(there.file.decode("utf-8", "replace")) if '"check"' in x]
        if with_check:
            try:
                c = json.loads(with_check[-1]).get("check") or {}
                linked = f" (its line links a check report of sha256 {c.get('sha256')})"
            except ValueError:
                linked = ""
    raise PublishError(f"{target.push_url} has a branch {branch} already, with another {rel}{linked}: merge or close "
                       "its pull request and delete the branch, then run again")


def _prs(gh: Gh, gi: GitHub, branch: str, owner: str | None) -> tuple[str | None, list[str]]:
    """(the open pull request of `owner` for `branch` into the index, the others' for a branch of that name): gh's
    --head matches the branch name in every fork, so only the head owner tells them apart."""
    got = gh.json("pr", "list", "-R", gi.slug, "--head", branch, "--state", "open", "--json",
                  "url,headRepositoryOwner,headRefName") or []
    mine, others = None, []
    for p in got if isinstance(got, list) else []:
        if not isinstance(p, dict) or p.get("headRefName") != branch:
            continue
        who = ((p.get("headRepositoryOwner") or {}).get("login") or "")
        if owner is not None and who.lower() == owner.lower() and mine is None:
            mine = p.get("url")
        else:
            others.append(f"{p.get('url')} (from {who or 'someone'})")
    return mine, others


def _deliver(plan: Plan, work: Path, tmp: Path, gh: Gh | None, target: _Target, there: _There,
             first: list[Write]) -> Plan:
    """The rest that can be read (the branch there already, an open pull request), then the writes after `first`:
    the fork, the push, the pull request."""
    gi = github(plan.index_url)
    plan.push_url = target.push_url
    plan.pushed = _pushed(there, target, plan.branch, plan.rel, plan.data)
    can_pr = gi is not None and gh is not None and target.owner is not None and github(target.push_url) is not None
    if can_pr:
        plan.pr_url, others = _prs(gh, gi, plan.branch, target.owner)
        for o in others:
            plan.warnings.append(f"another open pull request for a branch named {plan.branch}: {o}")
    plan.writes = list(first)
    if target.write is not None:
        plan.writes.append(target.write)
    where = f"to {target.push_url}" + (" (a new fork)" if target.new_fork else "")
    if plan.pushed:
        plan.rows.append(("branch", f"{plan.branch} onto {plan.base}, at {target.push_url} already"))
    else:
        lease = [f"--force-with-lease=refs/heads/{plan.branch}:{there.commit}"] if there.merged else []
        plan.rows.append(("branch", f"{plan.branch} onto {plan.base} ({plan.base_commit[:12]}), {where}"
                          + (f", over the merged branch of that name there ({there.commit[:12]}, every commit of it "
                             f"in {plan.base} already)" if there.merged else "")))
        refspec = f"{plan.commit}:refs/heads/{plan.branch}"
        url = target.push_url
        retry = target.new_fork

        def push() -> None:
            for attempt in range(3 if retry else 1):
                try:
                    gitsrc._run(work, "push", "--porcelain", *lease, "--end-of-options", gitsrc._plain(url), refspec)
                    return None
                except gitsrc.GitSourceError as e:
                    if attempt == (2 if retry else 0):
                        raise PublishError(f"git push to {url} failed ({e}): git asks no password here; for a GitHub "
                                           "https URL `gh auth setup-git` lets git use gh's login, or give --push-url "
                                           "with an ssh URL") from None
                    _sleep(5)
        what = (f"replace the merged branch {plan.branch} at {url} with this one" if there.merged
                else f"push the branch {plan.branch} to {url}")
        plan.writes.append(Write(what, ["git", "push", *lease, url, refspec], f"pushed {plan.branch} to {url}", push))
    if gi is not None and target.owner is not None:
        plan.compare_url = f"https://github.com/{gi.slug}/compare/{plan.base}...{target.owner}:{plan.branch}?expand=1"
    if plan.pr_url is not None:
        plan.rows.append(("pull request", f"{plan.pr_url} (open already)"))
    elif can_pr:
        head = plan.branch if target.owner.lower() == gi.owner.lower() else f"{target.owner}:{plan.branch}"
        body = Path(tmp) / "pr-body.md"
        body.write_text(plan.body, encoding="utf-8")
        argv = ["gh", "pr", "create", "-R", gi.slug, "--base", plan.base, "--head", head, "--title", plan.title,
                "--body-file", str(body)]

        def pr() -> str:
            out = gh.run(*argv[1:]).strip().splitlines()
            return out[-1].strip() if out else ""
        plan.writes.append(Write(f"open the pull request \"{plan.title}\" into {plan.base} of {gi.slug}", argv,
                                 "opened the pull request", pr))
        plan.gh_pr = True
    return plan


def carry_out(plan: Plan, confirm: Confirm, dry_run: bool, out: Callable[[str], None]) -> Result:
    """The plan's writes in order, each asked with confirm(write) first (dry_run: each printed as `would run:`, none
    run). Declined when confirm says no (or cannot ask: it raises Declined), saying what ran before it."""
    done: list[str] = []
    pr_url = plan.pr_url
    for w in plan.writes:
        if dry_run:
            out(f"would run: {w.command}")
            continue
        before = (f"; done before it: {', '.join(done)}" if done else "; nothing was written")
        try:
            ok = confirm(w)
        except Declined as e:
            raise Declined(f"{e}{before}") from None
        if not ok:
            raise Declined(f"not done: {w.what}{before}")
        try:
            got = w.fn()
        except PublishError as e:
            raise PublishError(f"{e}{before}") from None
        if w.argv[:3] == ["gh", "pr", "create"] and got:
            pr_url = got
        done.append(w.done)
        out(w.done)
    return Result(plan, done, pr_url, dry_run)


# ------------------------------------------------------------------ pkg publish


def prepare_publish(src, *, index: str | None, check_file: Path | None, check_url: str | None,
                    push_url: str | None, run_check: Callable[[], int], gh: Gh | None, tmp: Path,
                    out: Callable[[str], None]) -> Plan:
    """The plan of `pkg publish LIBRARY`: every check and read, nothing written but the temporary repository in `tmp`
    (and the report pkg check writes into the project when it runs, which is after every refusal that needs no
    report). Refused (PublishError, or the store's errors) when anything is not as publishing needs it."""
    m = pkgsource.need_manifest(src)
    tag, commit = pkgsource.at_tag(src)
    if not m.repository:
        raise PublishError(f"{src.where}: {mf.MANIFEST}: package.repository: missing: add the git URL consumers fetch "
                           "the package from")
    index_url = ix.url_of(index, src.prj.meta)
    nick = ix.nickname(index_url, src.prj.meta)
    if _local(m.repository) and not _local(index_url):
        raise PublishError(f"{src.where}: package.repository is a local path ({m.repository}): consumers of {nick} "
                           f"({index_url}) cannot fetch it: give the git URL they fetch from")
    check_public(src, m, index_url, nick)
    got = pkgsource.served(m.repository, tag)
    if got != commit:
        raise PublishError(f"{src.where}: {m.repository} does not serve {tag} at {commit[:12]}"
                           + (f" (it serves {got[:12]})" if got else " (no such tag there)")
                           + f": push the tag (`git push origin {tag}`); publish pushes nothing to the package's "
                           "repository")
    try:                                # from the URL consumers fetch: ls-remote above proved it serves the commit
        t = pkgsource.tree(m.repository, commit, src.subdir, tag)
    except (gitsrc.GitSourceError, mf.ManifestError, cas.StoreError) as e:
        raise PublishError(f"{m.repository}: {e}: publish reads the release from the repository consumers fetch") \
            from None
    mf.check_files(m, list(t.files), src.where, strict=True)
    work = new_work(tmp)
    need_identity(work)
    idx, base_commit = _update(index_url, nick)
    pin_base(work, idx, base_commit)
    rel = ix.rel_path(m.name)
    old = _blob(work, BASE, rel)
    listed = next((x for x in (ix.parse_file(old, m.name, f"{index_url}:{rel}", index_url) if old is not None else [])
                   if x.vers == m.version), None)
    if listed is not None:
        raise PublishError(f"{m.name} {m.version} is listed in {nick} already ({rel}"
                           + (", yanked" if listed.yanked else "") + "): a version is never replaced: raise [package] "
                           "version, commit and tag the new version")
    why, warnings = ix.name_problem(m.name, m.repository, idx)
    if why is not None:
        raise PublishError(f"{nick}: {why}")
    branch = f"undine/publish/{m.name}-{m.version}"
    title = f"{m.name} {m.version}"
    where = _where(m, tag, Path(check_file) if check_file is not None else checkreport.default_path(src), check_url,
                   gh)
    base = default_branch(index_url)
    target = _target(index_url, push_url, gh)
    there = _branch_there(work, target, branch, rel)
    bare = pkgsource.line_for(src, commit, t, index_url, None)         # the reads that refuse without a report: done
    path, data = _report(src, bare, check_file, run_check, out)
    report = json.loads(data.decode("utf-8"))
    served = _served(where, m, tag, path, data, gh, tmp)
    line = pkgsource.line_for(src, commit, t, index_url, served.check)
    new = ix.append_line(old, line, rel)
    c = index_branch(work, rel, new, branch, title)
    body = checkreport.summary(report, served.check, line, warnings=warnings)
    plan = Plan(title, index_url, nick, rel, branch, base, base_commit, c, index_url, body, new, line=line,
                check=served.check, warnings=list(warnings))
    plan.rows += [("repository", f"{m.repository} serves {tag} at {commit[:12]}"),
                  ("report", f"{path} (sha256 {served.check['sha256']}): passes"),
                  ("check", served.row),
                  ("index", f"{nick} ({index_url}) at {base_commit[:12]}, {rel}")]
    _deliver(plan, work, tmp, gh, target, there, [served.write] if served.write else [])
    plan.rows.append(("line", ix.line_text(line)))
    return plan


# ------------------------------------------------------------------ pkg yank


def parse_spec(arg: str) -> tuple[str, Version]:
    """NAME@VERSION, an exact version."""
    name, sep, vers = (arg or "").partition("@")
    try:
        if not sep or not mf.NAME.match(name):
            raise ValueError
        return name, Version.parse(vers)
    except Exception:
        raise PublishError(f"{arg}: give NAME@VERSION, e.g. analog_ip@1.2.0 (an exact version)") from None


def prepare_yank(name: str, vers: Version, *, index: str | None, meta: dict, undo: bool, reason: str | None,
                 push_url: str | None, gh: Gh | None, tmp: Path) -> Plan:
    """The plan of `pkg yank NAME@VERSION` (undo: un-yank): the line rewritten in place (index.yank_rewrite, every
    other byte kept) on a branch of the index, as publish delivers its own."""
    index_url = ix.url_of(index, meta)
    nick = ix.nickname(index_url, meta)
    rel = ix.rel_path(name)
    work = new_work(tmp)
    need_identity(work)
    idx, base_commit = _update(index_url, nick)
    pin_base(work, idx, base_commit)
    old = _blob(work, BASE, rel)
    if old is None:
        raise PublishError(f"{nick} lists no package {name}")
    new = ix.yank_rewrite(old, name, vers, yanked=not undo, where=rel)
    verb = "unyank" if undo else "yank"
    title = f"{verb} {name} {vers}"
    branch = f"undine/{verb}/{name}-{vers}"
    base = default_branch(index_url)
    target = _target(index_url, push_url, gh)
    there = _branch_there(work, target, branch, rel)
    c = index_branch(work, rel, new, branch, title)
    now = next(x for x in ix._lines(new.decode("utf-8")) if x.strip() and ix.parse_line(x, rel).vers == vers)
    who = None
    if gh is not None:
        try:
            who = gh.run("api", "user", "--jq", ".login").strip() or None
        except PublishError:
            who = None
    what = ("Un-yank" if undo else "Yank") + f" {checkreport._code(name)} {checkreport._code(str(vers))} in `{rel}`: "
    what += ("resolution may choose it again." if undo else "resolution skips a yanked version; a project that locks "
             "it keeps it, and `pkg status` warns.")
    lines = [what, ""]
    if reason:
        lines += [f"Reason: {checkreport._code(reason, limit=500)}", ""]
    if who and _LOGIN.match(who):
        lines += [f"Requested by {checkreport._code(who)} (their gh login).", ""]
    lines += ["The line as it now reads:", "", "```json", now.replace("```", "'''"), "```", ""]
    plan = Plan(title, index_url, nick, rel, branch, base, base_commit, c, index_url, "\n".join(lines), new)
    plan.rows.append(("index", f"{nick} ({index_url}) at {base_commit[:12]}, {rel}"))
    _deliver(plan, work, tmp, gh, target, there, [])
    plan.rows.append(("line", now))
    return plan
