# コマンドラインと設定

<a id="command-line"></a>
## コマンドライン

| コマンド | |
|---|---|
| `python -m undine serve [--host 127.0.0.1] [--port 8700] [--llm-policy ...] [--mcp] [--import-root DIR] [--dep-root DIR] [--dep-host HOST] [--stop-jobs]` | サーバーを起動。`--import-root`(複数指定可、既定はホーム)は、UI が GDS / OASIS を取り込める場所を制限します。`--dep-root`(複数指定可、既定はなし)は、ブラウザと HTTP API がローカルのリポジトリ(`file://`、`/path`、`~/path`)から[ライブラリの依存関係](../guide/libraries.ja.md)を追加、更新、同期できるディレクトリを指定します。指定しなければローカルのリポジトリはすべて拒否します(`lib` コマンドはどれでも受け付けます)。`--dep-host`(複数指定可)は、ブラウザと HTTP API が依存関係やインデックスを取得してよいリモートのホストを足します。指定しなければ、このマシンが設定するインデックスのホスト(既定のインデックスの `github.com` と、`$UNDINE_HOME/config.toml` にあるもの)からだけ取得します。`lib` と `pkg` のコマンドはどのホストからも取得します。再起動しても作業は失われません([サーバーの再起動](#restarting-the-server)): シミュレーションは走り続け、次のサーバーが引き継ぎます。`--stop-jobs` を付けると、このサーバーが止まるときにシミュレーションも止めます |
| `python -m undine new PROJECT [--pdk sky130A]` | PDK に固定したプロジェクトを作成(名前だけなら、Undine が PCell を動かせる版を選ぶ。テストした版が先)。undine.lock も作る(`created undine.lock (format 1)`) |
| `python -m undine set-pdk PROJECT PDK` | プロジェクトを別の PDK バージョンに固定し直す。例: `sky130A@8afc8346a57f`(`pdk_history` と undine.lock に記録。undine.lock がなければ作る。プロジェクトがすでに持つバージョンを指定すると `already ...` と表示し、undine.lock の固定がないか別のものであるときだけ書く。[プロジェクトを別の PDK バージョンへ移す](../guide/pdks.ja.md#moving-a-project-to-another-pdk-version)を参照)。format 2 の lock は format 2 のままで、新しい PDK の固定(commit 全体と木のハッシュ。PDK を読んで作るので、初めてなら数秒かかる)を得る。すでに固定している PDK なら、固定はそのまま。固定済みの[パッケージ](../guide/libraries.ja.md#pdk-compatibility)が新しい PDK を受け入れないときは、何も変えずに拒否する: `error: the PDK ... is not accepted by N locked packages:` に続いて、パッケージごとにその経路と理由を 1 行ずつ(終了コード 1)。ストアにもインストールにもない固定済みのパッケージは `run lib sync first` として拒否する。プロジェクトがすでに指定している PDK なら拒否しない |
| `python -m undine import PROJECT LIB FILE`(`.gds` または `.oas`) | レイアウトを取り込む(ライブラリがなければ作成) |
| `python -m undine pdk list`(`pdks` でも同じ) | 見つかった PDK の一覧。commit 全体、どこから来たか(`ciel`、`volare`、素のディレクトリなら `-`)、ディレクトリ、入っているライブラリを示す([PDK の確認](../guide/pdks.ja.md#checking-your-pdks)を参照) |
| `python -m undine pdk verify PROJECT [--pin] [--network]` | 入っている PDK のハッシュを取り(初回は数秒。その後はスタンプの変わったファイルだけ)、undine.lock の固定と比べる。違うものを部分とファイルごとに示し、最後に `PDK <状態>`(`verified`、`unverified`、`modified`、`missing`、`not pinned`、`other version`)。PDK が変更されている、ない、別のバージョンである、または固定したライブラリが入っていなければ終了コード 1。`--pin` なしでは undine.lock を書かない。`--pin` は、ここに入っているとおりに PDK を固定し(commit 全体、ciel の取得元、ライブラリ、部分ごとの木のハッシュ)、undine.lock を format 2 で書く(ほかのエントリはそのまま)。format 2 の lock では固定し直し、前の固定に対してどうだったかを示す。新しい固定が合わない固定済みのパッケージは `! CHAIN: does not fit the PDK ...` の行になり、拒否にはならない(終了コードは PDK のもの)。`--network`: commit がここに入っていない 12 文字の id を `ciel ls-remote` で調べてよい。[PDK をファイルで固定する](../guide/pdks.ja.md#pinning-the-pdk-by-its-files)を参照 |
| `python -m undine pdk fetch PROJECT [--yes] [--network]` | プロジェクトの PDK を ciel で入れる。ファミリー、variant、commit、ライブラリ、ciel の取得元、入れる先のルートを示して尋ね(`--yes` なら尋ねない。答えがないか `y` でなければ `not fetched`、終了コード 1)、`ciel fetch` を動かし、PDK を lock と比べる。ルートは、探す PDK のルートのうち ciel が入れられる最初のもの。`~/.volare` しかなければ拒否する。動いているサーバーは **PDK を再検出**(または `POST /api/pdks/rescan`)の後に見つける。[プロジェクトの PDK を取得する](../guide/pdks.ja.md#fetching-a-projects-pdk)を参照 |
| `python -m undine pdk tested FAMILY [--all]` | ciel の family(`sky130`、`gf180mcu`、`ihp-sg13`)について、Undine で動作確認した PDK の commit を、その組み込みのプロファイルから表示する。`--all` なら動作確認した commit をすべて 1 行ずつ(最初が既定)。組み込みのプロファイルにない family なら終了コード 1。`./setup.sh pdk` がこれを読む。PDK は探さない。[PDK のプロファイル](../guide/pdks.ja.md#pdk-profiles)を参照 |
| `python -m undine pdk enable FAMILY [COMMIT]` | `ciel enable --pdk-family FAMILY COMMIT`。COMMIT の既定は動作確認したもの(`pdk tested`)。コマンドを表示し、続けて ciel の出力を出す。終了コードは ciel のもの。グローバルな `--pdk-root` を付けると、`pdk fetch` と同じく、そのうち ciel が入れられる最初のルートに入れる(`ciel enable --pdk-root ROOT ...`)。`pixi run pdk` は `pdk enable sky130` を実行する。`pdk fetch` と違い、プロジェクトは要らず、lock とは何も比べない |
| `python -m undine store verify [--dry-run]` | [ストア](data.ja.md#the-store)のすべてのファイルと木の記録をハッシュし直し、名前と合わないものを消し(`--dry-run` なら消すものを示すだけ)、書き込めるオブジェクトを読み取り専用に戻す。何か問題があれば終了コード 1。消したものを使っていたプロジェクトでは `lib sync` を実行する。入っているファイルから取り込み直すか、取得する |
| `python -m undine store gc [--dry-run]` | ここのどのプロジェクトも固定も install もしていない、ストアの木の記録とファイルを消す。プロジェクトは、`--root` の下のもの、その changeset の作業コピー、ほかの場所で依存のコマンドを実行したもの(ストアが一覧を持つ)。`removed N tree records and M objects, <大きさ>` と表示する(`--dry-run` なら `would remove`)。読めない lock があれば、何も消す前に止まる(`nothing was removed: make these locks readable (or remove them), then run store gc again`、終了コード 1)。残したリポジトリ、PDK の記録、コンパイルしたモデルは残す |
| `python -m undine doctor` | 前提条件をチェック(`pixi run doctor`) |
| `python -m undine lib add PROJECT NAME GIT [--rev REV] [--subdir DIR] [--package P]` | [ライブラリの依存関係](../guide/libraries.ja.md)を追加し、undine.lock に固定: `NAME: COMMIT12 (N cells), locked in undine.lock`。[パッケージ](../guide/libraries.ja.md#packages)では `NAME: P VERSION at COMMIT12 (N cells, M internal), locked in undine.lock`、別のローカル名なら `  installed as NAME and P`、連れてきたパッケージごとに `  + P VERSION as NAMES, via REQUIRER`、[信頼の規則](../guide/libraries.ja.md#trusting-a-dependencys-code)が拒否するものを持つものごとに `~ LABEL: WHAT (not trusted): a simulation using it needs python -m undine lib trust PROJECT NAME` と表示する。`--package P`: リポジトリのマニフェストがパッケージ `P` を名乗っていなければならない(project.json に書く)。すべてを先に確かめ、すべての問題を示して一度に拒否し(`N problems with the dependencies:` と、問題ごとに `- ` の行)、何も変えない。依存関係を持つパッケージや別の名前のパッケージには lock の format 2 が必要(`needs lock format 2: run python -m undine lib lock PROJECT --format 2 first`)。新しい名前は、プロジェクトや PDK のライブラリ、`devices`、Xschem のライブラリや `symbol_paths` のフォルダの名前にはできない |
| `python -m undine lib update PROJECT NAME [--rev REV]` | 依存関係を別のバージョンに移す(インデックスのパッケージは `pkg update`)。変わったファイルと、それを使うセルを表示し、パッケージについては `  + P VERSION as NAMES`(連れてきた)、`  P: OLD @ C12 -> NEW @ C12`(動いた)、`  - P VERSION as NAMES: no longer needed` を表示。動いたものの信頼を project.json から取り除く。パッケージだけが配置している名前は拒否する: `NAME: placed by X; update or remove that instead` |
| `python -m undine lib remove PROJECT NAME` | 依存関係を、もう何も必要としないパッケージと一緒に削除: それぞれ `removed P VERSION (installed as NAMES)` か `removed NAME (git C12)`。ほかの依存関係がまだ配置しているパッケージは残す(`NAME: still placed by X`)。それらの信頼を project.json から取り除く。パッケージだけが配置している名前は update と同じく拒否する |
| `python -m undine lib trust PROJECT NAME [--untrust] [--yes]` | `NAME` としてインストールされた依存関係の中で[信頼の規則](../guide/libraries.ja.md#trusting-a-dependencys-code)が見つけるものを表示し(`NAME: P VERSION, trust key P@VERSION`、続いて見つかったものごとに、ファイル、属性、行、種類、テキストを 1 行)、`trust P@VERSION in PROJECT? [y/N] ` と尋ねて、project.json の `trusted` にキーを加える(`P@VERSION: trusted in PROJECT (...)`)。`--yes`: 尋ねない。端末がなく `--yes` もないとき、または `y` 以外の答えでは、何も信頼しない(終了コード 1)。`--untrust`: 尋ねずに信頼を取り消す。マニフェストのない依存関係のキーは `NAME@COMMIT12`。インストールされていない名前や、記録のないインストール(Undine が入れたものではない: `lib sync`)は拒否する。エージェントのツールや `undine call` のコマンドからは届かない |
| `python -m undine lib sync PROJECT [--offline]` | 依存関係をロックどおりにインストールし、project.json がもう指定しないものを削除(その `.undine/deps/<lib>/` と undine.lock のエントリ。`<lib>: removed <commit>` と表示)。全部か無か: 1 つでも失敗すると(リモートに届かない、ファイルがロックと合わない)、どれもインストールせず、どれも削除しない。各パッケージは lock が与えるすべてのローカル名でインストールし、固定した PDK に合わないものも `~ CHAIN: does not fit the PDK ...` の行を付けてインストールする。固定どおり: 何も解決し直さず、project.json の指定どおりに依存関係を固定していない lock は、何かを読む前に拒否する(project.json を変えた pull の後なら `lib lock` を実行)。ストアにある依存関係はそこから、ネットワークなしで入れる。`--offline`(または `UNDINE_OFFLINE=1`)では取得しない: ストアにも残したリポジトリにもないものを示し、何も変えない |
| `python -m undine lib lock PROJECT [--format 2]` | project.json の指定どおりに undine.lock が固定していないものを固定し(取得してインストールする。`<lib>: <commit> (sha ...)` と表示し、パッケージなら `, P VERSION` を付け、連れてきたパッケージは `  + P VERSION as NAMES, via REQUIRER`)、今使っている PDK とツールのバージョンを記録。パッケージの依存関係を lock がインストールしないエントリも解決し直す。`--format 2` は、その後に lock を format 2 で書く: PDK を木のハッシュで固定し(`pdk verify --pin` と同じ)、ツールを出どころと一緒に記録し、エントリはそのまま(次に `lib update` か `lib lock` が書くときに `tree` を得る)。format 2 の lock では PDK の固定に触れない。解決するものに format 2 が必要なとき(パッケージ自身の依存関係、別の名前のパッケージ)、`--format 2` は lock を変換して一度の書き込みで解決し、全部か無か: 拒否されれば format 1 の lock はそのまま。`--format 2` がなければそのヒントを示して拒否する。固定する PDK を受け入れないパッケージは拒否ではなく `! CHAIN: does not fit the PDK ...` の行 |
| `python -m undine lib status PROJECT` | ここで undine.lock と食い違うもの: PDK の行(その状態。`pdk verify` と同じ名前)、依存関係、続いて `! 問題`、`~ 警告`、`note:` の行、問題がなければ `as locked`。終了コード 1 は問題があるときだけ: ツールのバージョンや出どころの違い、Undine のバージョンの違い、ツールが固定されていないこと(`pixi.lock` の記録なし)は `~` の警告で、ここで見つかった実行ファイルと一緒に示す。PDK の未検証・未確認、Undine の別の commit、別の `pixi.lock` は注記。project.json がもう指定しないのに、まだインストールかロックされている依存関係は `leftover`。ローカル名ごとに 1 行: 依存関係の行の最後にパッケージとバージョン(別のローカル名なら `-> P VERSION`)と `trusted` か `not trusted`。別のパッケージが連れてきたパッケージは次の行に `via CHAIN`、別の名前で直接加えたパッケージの自身の名前の行は次の行に `= NAME`(同じ install) |
| `python -m undine pkg search [QUERY] [--index I] [--project P]` | [インデックス](../guide/libraries.ja.md#packages-from-an-index)のパッケージのうち、名前か説明に `QUERY` を含むものを 1 行ずつ表示する: `NAME VERSION  DESCRIPTION (LICENSE)`(yank されていない最新のバージョン)。`--index`: 略称か URL(省略時は既定のインデックス)。`--project`: その project.json が示す略称のため。合うものがないときは終了コード 1 |
| `python -m undine pkg info PACKAGE [--index I] [--project P]` | 最新のバージョンが示すもの(git、コミット、木、ライセンス、PDK、依存ごとの `needs`、exports)と、一覧にある全バージョン(`(yanked)` の印つき) |
| `python -m undine pkg add PROJECT PACKAGE[@REQ] [--as NAME] [--index I]` | インデックスのパッケージを追加する: yank されておらず、PDK に合い、すべての要求が受け付ける最新のバージョンを、それが必要とするパッケージと一緒に。`PACKAGE VERSION at COMMIT12 (N cells), requirement REQ, locked in undine.lock` と、連れてきたパッケージごとに `  + P VERSION as NAMES, via REQUIRER` を表示。`@REQ` を省くと、project.json に書く要求は取ったバージョンに `^` を付けたもの。`--as`: 別のローカル名。lock の形式 2 が必要。`lib add` と同じように確かめ、拒否する |
| `python -m undine pkg update PROJECT [NAME ...] [--version REQ] [--dry-run] [--rewrite-refs] [--no-reports] [--json]` | インデックスを取得し直し、指定したパッケージ(省略時は project.json にあるインデックスのパッケージすべて)を、それだけがたどるものと一緒に、要求が受け付ける最新のバージョンに動かす: 動いたパッケージごとに `P: OLD -> NEW`、何も動かないときは `NAME: as locked`。その下にセルごとに `renamed  OLD -> NEW`、`changed  CELL: VIEWS`(シンボルのピンは `symbol (pins + en, - b, moved out)`)、`added`、`removed`、`(exported)` と `placed by LIB/CELL`。公開者のチェックの報告で変わったスペックの結果ごとに `spec  CELL ID: FROM -> TO`、ストアにない報告には `specs  ...`。続けて `used by` の行。動いたバージョンの index の行がリンクするチェックの報告を先にストアに取得する(https で、SHA-256 を確かめる。失敗は `~ P V: check report not fetched: WHY` で、更新は続ける)。`--no-reports` では取得しない。更新が名前を変えたセルへの参照は `~ N reference(s) to cells D renamed (...): run ... pkg renames PROJECT --rewrite`(ダウングレードの後は `pkg renames PROJECT D --from V --rewrite`。V は前のバージョン)。`--rewrite-refs` で書き換える(`rewrote N reference(s) in ...`)。`--dry-run`: 解決してストアに取得し、同じ報告を出し、何も変えない(`would rewrite ...`)。`--version`: 1 つの名前について新しい要求を project.json に書く。`--json`: NAME が一つなら `{name, dry, review, renames, rewritten?}`、いくつもならそのリスト、project.json にインデックスのパッケージがなければ `[]` |
| `python -m undine pkg renames PROJECT [NAME] [--from VERSION] [--rewrite] [--json]` | 依存が名前を変えたセルで、固定したバージョンにもうないものへのプロジェクトの参照(固定した manifest の `[renames]` による): `LIB/CELL INSTANCE: D/OLD.sym -> D/NEW.sym (version V)`。残っている間は終了コード 1。`--rewrite` はそのインスタンスのシンボルを新しいものにし、回路図ごとにそのライブラリの履歴に `rewrite_refs` を記録する(終了コード 0)。書き換えないものは `~` で示す: パッケージにないセルへの改名と、参照があるときは古いセルを名指しする意図とそのレイアウトのコピー。依存の操作がプロジェクトを持っている間は拒否する。`--from VERSION`(NAME と一緒に。NAME は lock が置く名前ならどれでもよく、ほかのパッケージが持ち込んだものも含む): NAME が前に VERSION で固定されていた、つまりそのバージョンの manifest にしか改名がないダウングレード(行はインデックスのローカルのコピーから、木はストアから) |
| `python -m undine pkg outdated PROJECT [--offline]` | 新しいバージョンがある、固定したインデックスのパッケージごとに、固定したもの、要求が受け付ける最新のもの(パッケージだけが配置するものは `-`)、一覧にある最新のもの、`direct` または配置する側の `via` を表示。先に各インデックスを取得する(`--offline`: 手元の写しを読む) |
| `python -m undine pkg tree PROJECT` | 固定したとおりの依存を木で表示する(`(*)`: 上ですでに表示した) |
| `python -m undine pkg why PROJECT PACKAGE` | プロジェクトから、固定したパッケージまでのすべての経路 |
| `python -m undine pkg lock PROJECT` | `lib lock` と同じ |
| `python -m undine pkg remove PROJECT NAME` | `lib remove` と同じ |
| `python -m undine pkg migrate PROJECT NAME [--index I]` | git の依存 `NAME` を、インデックスのパッケージに変える。インデックスに install したバージョン(その manifest のもの。手元の写しになければ一度取得し直す)があり、そのバージョンの含めるファイルが install したものとファイルごとに等しいときだけ: `NAME: now P VERSION from URL, requirement =VERSION` と、もう install しないファイル(manifest の `[files] include` の外のもの)を表示。書く要求は `=VERSION` で、`pkg update PROJECT NAME --version ^VERSION` で緩める。format 1 の lock は、`lib lock --format 2` と同じように先に format 2 に変換する。manifest のない依存、インデックスにないバージョン、違うファイルがあるときは、何も変えずに拒否する |
| `python -m undine pkg sync PROJECT [--offline] [--from-vendor DIR]` | `lib sync` と同じ。`--from-vendor`: まず `pkg vendor` が `DIR`(テープアウトのバンドル、またはその `vendor/`)に書いた木をストアに読み込む。どのファイルもストアに入れる前に、ディレクトリごとにハッシュして undine.lock と比べる(`NAME: imported from vendor/DIR`、`in store`、`not vendored`)。続いてオフラインでインストールする: リポジトリもネットワークも要らない。vendor したファイルが変わっている、増えている、消えているときは拒否し、何も読み込まない([ライセンスと vendor](../guide/libraries.ja.md#licences-and-vendoring)) |
| `python -m undine pkg licenses PROJECT [--json]` | 固定したすべての依存関係のライセンス(パッケージはマニフェストから、なければ手元のインデックスの写しから。素の git 依存には記録がなく、最上位の `LICENSE`、`COPYING`、`NOTICE` のファイルを示す)と PDK のライセンス。ストアとインストールを読むだけで、何も取得しない。`--json`: `pkg vendor` が書くのと同じ `LICENSES.json` |
| `python -m undine pkg vendor PROJECT DIR [--offline] [--yes]` | `DIR/vendor/` を書く: 固定したすべての木を普通のファイルとして(`<package>@<version>/`、素の git 依存は `<name>@<commit>/`)、`vendor.json`、`LICENSES.json`、`LICENSES.md`。木ごとに `DIR: N files, B bytes` と表示する。書いた木はどれも、`vendor/` を置く前にハッシュし直して lock と比べる。ストアにもインストールにもない木は、`fetch them from their repositories? [y/N]` と尋ねてから取得する(`--yes`: 尋ねない。`--offline`: 拒否し、何も書かない)。`DIR/vendor/` がすでにあれば拒否する。PDK は記録するだけで、コピーしない |
| `python -m undine pkg index list [--project P]` | ここで知っているインデックス(`undine`、`~/.undine/config.toml` の [indexes]、project.json の `indexes`)と、その URL、最後に取得したコミット |
| `python -m undine pkg index update [NAME ...] [--project P]` | インデックスを取得し直す(省略時は知っているものすべて): それぞれ `NAME: COMMIT12` |
| `python -m undine pkg index add NAME URL [--project P]` | インデックスに略称を付ける: `~/.undine/config.toml` の `[indexes]` に `NAME = "URL"` を書く(ファイルのほかの部分はそのまま)。`--project` ならプロジェクトの project.json の `indexes` に書き、クローンでも見つかる。その名前がすでにその URL なら何も変えない。別の URL の名前は拒否する |
| `python -m undine pkg index check [DIR] (--base REV \| --all) [--url URL] [--json] [--summary FILE]` | DIR(省略時は `.`。インデックスのクローンの最上位で、HEAD の `config.json` が format 1。ファイルはすべて作業ツリーでなく git のオブジェクトから読む)について[インデックスの CI](../guide/libraries.ja.md#the-indexs-ci) を実行する: `--base REV` なら HEAD が REV とのマージベースから加えたか yank した行(すべて 0 ならすべてのファイルを新しいものとする。`config.json` と `.github/` は前からあるものとする)、`--all` ならすべての行(yank したバージョンの問題は警告にする)。`--url` はインデックスの公開の URL(省略時はクローンの `origin`。既定のインデックスの URL の別の書き方、つまり `.git` のないものやホストの大文字小文字の違うものは `https://github.com/kadomoto-lab/undine-index.git` とみなす)。`index` のない依存はそこのもので、行がローカルのパスを書けるのはそれがローカルのときだけ。`index DIR at HEAD12: ...`、行ごとに `line PATH:N NAME VERSION (CHANGE)` とその `git`、`tree`、`report`、`code` の行、警告ごとに `~`、問題ごとに `!`、最後に `passes` か `N problem(s): the index CI does not pass` を表示する。パッケージから来た文字で始まる行はない。`--json` は代わりに[結果](data.ja.md#index-check-result)を、`--summary FILE` は Markdown の要約を追記する(`$GITHUB_STEP_SUMMARY`)。終了コードは通れば 0、問題かエラー(`error: ...`: インデックスのチェックアウトでない、コミットでない `--base`、`--base` も `--all` もない)なら 1、使い方の誤りは 2 |
| `python -m undine pkg index workflow [--undine-ref REF]` | インデックスのリポジトリが `.github/workflows/undine-index.yml` としてコミットする GitHub Actions のワークフローを表示する(プルリクエストごとに `pkg index check` を、頼めば `--all` を実行する)。`--undine-ref` はインストールする undine-eda の commit かタグ(省略時は `main`。完全な commit か、英数字と `. _ / -` の名前) |
| `python -m undine pkg init LIBRARY [--name N] [--version V] [--license SPDX] [--repository URL] [--force]` | [公開するライブラリ](../guide/libraries.ja.md#publishing-a-library)の `LIBRARY/undine-package.toml` を書く。`LIBRARY` はライブラリのディレクトリ(`project.json` まで上にたどってプロジェクトを見つける)か `PROJECT/LIBRARY`。依存関係や PDK のライブラリは拒否する。省略時: 名前はライブラリの名前、バージョンは `0.1.0`、公開するセルはシンボルのあるセル、`[files] include` は設計の例のもの、`[pdk]` はプロジェクトの PDK から(`commits` と `built_with` はその完全なコミット)、ライブラリの回路図が置くプロジェクトのインデックスの依存関係(ロックしたバージョンに `^`)、repository は git の remote `origin`。置かれている git 依存やプロジェクトのライブラリはコメントとして書く。推測した値をそれぞれ表示し(`  KEY  VALUE (どこから)`)、足りないもの(ライセンス、repository、PDK のコミット)は `~` で示す。`--license` は SPDX の式でなければならない(構文だけを確かめる)。すでにある manifest は `--force` のときだけ置き換える |
| `python -m undine pkg pack LIBRARY [--index I] [--check FILE --check-url URL]` | リリースの[インデックスの行](../design/packages.ja.md#index)を表示する: パッケージのサブディレクトリにコミットしていない変更も追跡していないファイルもなく、HEAD がタグ `v<version>`(リポジトリに複数のパッケージがあれば `<name>-v<version>`)にあること。そうでなければ、何をすればよいかを示して拒否する。木はローカルのリポジトリの blob から、利用する側と同じようにハッシュする。`--index`(省略時は既定のインデックス)と違うインデックスの要求には、その URL を書く。`check` は `--check`(その SHA-256)と `--check-url`(https の URL)を両方与えたときだけ書く。git 依存や `repository` のない manifest は拒否する |
| `python -m undine pkg check LIBRARY [--no-run] [--index I] [--offline] [--out FILE] [--json] [--jobs N] [--timeout SECONDS] [--fresh] [--previous VERSION\|none] [--previous-report FILE]` | 公開に要るものを `<project>/.undine/check/<name>-<version>/undine-check.json` に書く(`--out`: 別の場所に。`--json`: 表示もする)。PDK の要らない検証: リポジトリが HEAD のタグを渡すこと(`--offline`: 確かめない)、ファイルのサイズ(`UNDINE_PKG_FILE_MAX`)と LFS のポインタ、ライセンス、依存関係(git 依存がないこと。インデックスから解決する。`--offline` でなければ先にインデックスを取得する)、`built_with` がプロジェクトの PDK のコミットと等しいこと、回路図が置くライブラリ、公開するセルの意図にあって公開するファイルにないスペック、信頼の規則が拒否するものを示したコードブロックと RTL の一覧。次に実行: タグの木の上で、`.undine/check/<name>-<version>/work/` で(プロジェクトの PDK はインストールが要る。依存関係はその lock が固定するバージョン)、公開する各セルのシンボルの検証とネットリスト、レイアウトのある各セルの DRC(`[checks]` の deck とオプション。PDK のプロファイルが Magic でサインオフするところでは Magic の `drc(full)` も。免除は規則の名前で両方に効く)、レイアウトと回路図のある各セルの KLayout の LVS、公開するセルのスペック。Undine が生成した PCell の変種と、パッケージの別のレイアウトのセルが置くレイアウトだけのセル(マクロの標準セル)は、`[exports]` が名指ししなければ、単独ではなくそれを置くセルの中で検証する。前と同じ入力の実行は再利用する(`--fresh`: しない)。`--jobs`: 同時に動く DRC / LVS のジョブ(`UNDINE_PKG_CHECK_JOBS`)。`--timeout`: 実行全体の上限(`UNDINE_PKG_CHECK_TIMEOUT`)。過ぎると動いているものを止め、報告は incomplete になる。`--no-run`: PDK の要らない検証だけ(報告は通らない)。semver の報告(`--no-run` でも作る)は公開するセルを前のバージョン(インデックスにある、取り下げられてもプレリリースでもない、いちばん新しい下のバージョン、なければいちばん新しい下のリリースタグ(プレリリースでないもの)。`--previous VERSION`: そのバージョン、`--previous none`: 最初のリリース)と比べ、変更が要るより上げ方の小さいバージョンを通さない。実行したときは、前のバージョンの報告(`--previous-report FILE`、なければプロジェクトの `.undine/check/<name>-<previous>/undine-check.json`)以来結果の変わったスペックを一覧にする。要約、`semver   after 1.0.0 (index): needs major, raises patch`(か `no previous version (...)`。前のバージョンと比べられないときは `error: ...`)と 10 までの変更、セルごとの 1 行(`cell  inv  symbol ok  netlist ok  drc ok (klayout 0, magic 0; 1 waived)  lvs match  specs 3/3 met`)、実行(`done: 7 new, 3 reused, jobs in ...`)、警告ごとに `~`、問題ごとに `! CHECK: [CELL: ]MESSAGE`、`wrote FILE (sha256 HEX): passes` か `does not pass` を表示する。終了コードは、報告が通れば 0、通らなければ 1(`error: ...` も 1: タグの上できれいでないパッケージ、同じバージョンの別の `pkg check` が動いている、バージョンより下でないか、インデックスにもタグにもない `--previous`。何も実行する前に拒否する)、Ctrl-C で 130(実行を止め、報告は書かない) |
| `python -m undine pkg publish LIBRARY [--index I] [--check FILE] [--check-url URL] [--push-url URL] [--yes] [--dry-run]` | リリースの [index の行](../design/packages.ja.md#index)を index(既定は既定の index)にプルリクエストとして加える。パッケージのリポジトリには何も push しない。確認はすべて先に行う: `repository` と、別の index からの各依存の index が、ローカルのパスでない(index もローカルならよい)ことと、ユーザーやパスワードを含まないこと(行もプルリクエストも公開される)。`repository` の URL が HEAD でタグを渡すことと、そこから読んだ木。取得し直した index がそのバージョンを(yank されていてもいなくても)載せておらず、名前の規則に通ること(予約した名前や、`_` を除くと別のリポジトリの載っている名前に等しいものは拒否)。git に `user.name` と `user.email` があること。この木について通った検証の報告(`--check FILE`、なければプロジェクトのもので、ないか別の commit や木のものなら `pkg check` が作り直す)。報告は `check: {url, sha256}` でリンクする: `--check-url`(そのバイトを渡すこと。https で匿名で読む)、なければ GitHub のリポジトリではタグの release の asset `undine-check.json`(`gh release upload`、タグに release がなければ `gh release create --verify-tag`。下書きは拒否)。行はあなたとして index の既定のブランチの上に `undine/publish/<name>-<version>` でコミットし、`--push-url` へ、なければ gh が push できると言えば index へ、そうでなければあなたの fork へ(`gh repo fork`)、それ以外は index の URL へ push する。そして `gh pr create`。本文は報告の要約とリンクと SHA-256。書き込みはそれぞれ表示して(`will run: COMMAND`)`[y/N]` で尋ねる。端末がなければ `--yes` のないかぎり拒否。`--dry-run` は各 `would run:` と本文を表示し、どれも実行しない。済んだもの(asset、この行のブランチ、あなたの開いたプルリクエスト)は繰り返さない。別の行かほかの変更のあるブランチは拒否し、マージ済みのものは置き換え(`--force-with-lease`)、別のバイトの release の asset は置き換えず拒否する。報告の要らない拒否は `pkg check` の実行の前に行う。計画(`repository`、`report`、`check`、`index`、`branch`、`line`)、警告ごとに `~`、そして `opened URL`、`the pull request URL is open already`、(gh がなければ)`pushed BRANCH to URL` に続けて `open a pull request from BRANCH into BASE of INDEX` を表示する。終了コードは 0、拒否か断った書き込み(`error: not done: ...; done before it: ...`)では 1 |
| `python -m undine pkg yank NAME@VERSION [--undo] [--index I] [--project P] [--reason TEXT] [--push-url URL] [--yes] [--dry-run]` | 載っているバージョンに同じやり方で yank の印を付ける(`--undo`: 取り消す)。その行をその場で書き換えたブランチ `undine/yank/<name>-<version>`(`undine/unyank/...`。ファイルのほかのバイトはそのまま)と、`--reason` とあなたの gh のログイン名を書いたプルリクエスト。index が載せていないパッケージやバージョン、すでに yank した(していない)ものは拒否。書き込み、問い、`--yes`、`--dry-run`、終了コードは `pkg publish` と同じ |
| `python -m undine git-setup PROJECT` | プロジェクトを、レイアウトのセルをテキストで差分表示し([git でのバージョン管理](data.md#version-control-with-git))、セルのファイル(`.sch`、`.sym`、`.oas`、`.netlist.yaml`、`.intent.yaml`)と操作ログをオブジェクト単位で、`project.json` と `undine.lock` をエントリ単位でマージする git リポジトリにする([意味的な差分とマージ](../design/merge.md))。criss-cross マージのマージベースも同じようにマージする(`merge-driver --virtual-base`)。保存していないレイアウトの編集を断る pre-commit フック(`precommit`)も入れる(リポジトリ独自のフックがあるとき、`core.hooksPath` が設定されているときは入れず、加えるべきコマンドを表示する)。以前に設定したプロジェクトも、もう一度実行すれば更新される(自分で入れたフックでは `undine precommit` を実行する行だけを置き換え、フックに加えた行は残す。`.gitignore` に足りない Undine 自身の出力の行(あとから加わった `/changesets/requests/` など)は末尾に加えて表示し、ほかの行はそのまま残す)。クローンごとに実行する。何もコミットせず、リポジトリにまだコミットがないときはそう表示する(採用した changeset は、コミットのあるブランチにだけコミットされる。プロジェクトのファイルをコミットするか、履歴パネルの **最初のコミットを作成** を使う。履歴パネルの **git をセットアップ** は、`git init` をしたときにそのコミットも作る) |
| `python -m undine textconv FILE.oas` | レイアウトファイルを並べ替えたテキストとして出力(`git-setup` が登録する差分ドライバ) |
| `python -m undine merge-driver [--virtual-base] BASE OURS THEIRS PATH` | `git-setup` が登録するマージドライバ(`python -P -m undine merge-driver %O %A %B %P` として。`-P` のない Python 3.10 では、今のディレクトリをモジュールの探索パスから外す前置きを付けた `python -c '<前置き>' merge-driver ...` として。git はこれをリポジトリの最上位のディレクトリで実行するが、そこにあるファイルが読み込まれることはない)。両方のブランチが変えたファイルに対して git が実行する。マージした結果を `OURS` に書き、次に報告を `.git/undine-merge/PATH.json` に書き(報告はそのクローンの中にだけある)、マージした内容か、残った衝突(1 つだけなら、ファイルがそれをどうしたかを言うその衝突自身の説明)と次に実行するコマンドを 1 行で表示する。衝突が残るとき(そのときファイルは衝突ごとに ours の値を持つ)と、マージに失敗したとき(ファイルは ours のままで、報告にエラーが入る)は終了コード 1。`--virtual-base` を付けると(`merge.undine.recursive` が指す `merge.undine-base.driver` として登録される)、criss-cross マージの複数のマージベースを 1 つにマージするために git が実行するドライバになる: きれいにマージできればマージした結果を、そうでなければ(衝突が残る、またはエラー)マージベースに共通のベース `BASE` をそのまま(ないときは空)書く。こうしてマージ自体が両方のブランチの変更を見て、一方のブランチの解決を取るのではなく衝突で止まる。終了コードはどちらでも 0 で、報告は書かず、ベースを取ったときだけ 1 行表示する |
| `python -m undine resolve PATH [--theirs ID ...] [--ours ID ...] [--all-theirs] [--all-ours]` | 衝突したファイルを git のインデックスからもう一度マージし、指定した衝突は指定した側を取る(`--all-theirs` / `--all-ours` は残っている衝突すべて)。決めた内容は実行のたびに積み重なる。`PATH` は今のディレクトリからでも、ドライバが表示するとおりリポジトリの最上位からでもよい(`:/PATH` は最上位から)。解決済みにするのは `git add :/PATH`。衝突が残る間は終了コード 1 |
| `python -m undine merge-check [DIR] [--commit C] [--json]` | プロジェクトのディレクトリ `DIR`(既定は今のディレクトリ)で、マージ、cherry-pick、rebase の途中、またはマージコミット `C` について: まだ残っている衝突、警告、DRC / LVS で確認すべきセル(階層がどちらのブランチにもなかった形になったセル)。警告はドライバの報告から取り、報告はマージしたクローンの中にだけある。マージコミットでは、まとめたファイルのうちここに報告のないものを示す(その警告は分からない)。octopus マージ(`git merge A B`)では、すべてのブランチをそれぞれ一方の側として扱う。octopus マージはドライバを実行しないので、コミットには報告がなく、衝突で止まっている間は `resolve` でマージしたファイルにだけ報告がある。そのようなファイルが行単位でマージされたことも伝える。rebase や複数のコミットの cherry-pick の途中では、git が止まったコミットだけを扱い、それより前に適用したコミットがあればそう伝える(その警告はマージしたときに表示済み)。theirs にあたるコミットが残らない `git merge --squash`、`git cherry-pick -n`、`git stash pop` の後は、衝突したファイルとその衝突・警告を示し、確認すべきセルは示さない。衝突したファイルがある間は終了コード 1 |
| `python -m undine precommit` | `git-setup` が入れる pre-commit フック。インデックスの操作ログ(ステージした `history/<lib>.jsonl`)に、セルのファイルへ保存していないレイアウトの編集があれば、ライブラリとセルを示してコミットを断る(終了コード 1)。Undine でレイアウトを保存してファイルをステージし直すか、ジャーナルのままコミットするなら `--no-verify` を付ける([理由](data.md#save-layouts-before-committing))。マージや cherry-pick を締めくくるコミットでは、それを締めくくる間に加えた保存していない編集(どちらのブランチのログにもないもの)だけを断る。ブランチの編集のうちどれを保留にしておくかは、マージが決めている。`git merge --squash`(相手のブランチは `SQUASH_MSG` が最初に挙げるコミット)と `git cherry-pick -n` でも同じで、ここでマージがコピーしてまだコミットしていないジャーナルの記録(`merged_seq` があり、HEAD のログにないもの)は断らない |
| `python -m undine diff OLD NEW [--kind K] [--json]` | 2 つのファイルの意味的な差分。マージと同じ同一性を使う(ビューはファイル名から、または `--kind schematic`、`symbol`、`layout`、`netlist`、`intent`、`log`) |
| `python -m undine diff --rev A [B] [--dir DIR] [--json]` | リビジョン `A` から `B`(既定は作業ツリー。git が無視しない、まだ追跡していないファイルも含む)までに変わった、プロジェクトの各ファイルの意味的な差分。レイアウトではレイヤごとの XOR の面積も示す |
| `python -m undine mcp-stdio [--url URL] [--ui-url URL] [--ssh HOST] [--no-start] [--no-open]` | デスクトップの AI アプリ向けのローカル MCP の入口。サーバーを起動または再利用し、レビューを開く([設計エージェントと MCP](../guide/assistant.md#desktop-clients-the-local-launcher))。`--ssh` では `HOST` 上のサーバーに SSH のポート転送でつなぐ([Undine が別のマシンにある場合](../guide/assistant.md#undine-on-another-machine)) |
| `python -m undine mcpb [--out FILE]` | Claude Desktop の拡張を作る(`pixi run mcpb`。`dist/` に出力) |

共通のオプション: `--root DIR`(プロジェクトのルート。既定は `$UNDINE_ROOT` または `~/undine-projects`)と `--pdk-root DIR`(複数指定可。
既定の PDK のルート `$PDK_ROOT`、`~/.ciel`、`~/.volare` の代わりに使います。[Undine が PDK を探す場所](../guide/pdks.ja.md#where-undine-looks-for-pdks)を参照)。

`lib` コマンド、`pdk verify`、`pdk fetch`、`set-pdk` は、何かを変える前に undine.lock を読みます。読めない lock は 1 行(`undine: ...`、
終了コード 1)で拒否し、project.json、undine.lock、`.undine/deps/` はそのまま残します: より新しい形式の lock(`undine.lock has format 3,
made by a newer Undine (this one reads formats 1 and 2) ...`。Undine を更新してください)、または正しい JSON でないか、どの Undine も
書かない `format` を持つ lock(直すか、`git checkout undine.lock`)。`format` のない lock は format 1 として読みます。
[トラブルシューティング](../troubleshooting.ja.md#undinelock-has-format-3-made-by-a-newer-undine)を参照してください。

**lock の形式。** 今のコマンドは format 1 で書き、format 2 の lock は format 2 のまま書きます。lock を format 2 にするのは
`pdk verify PROJECT --pin` と `lib lock PROJECT --format 2` の 2 つだけです([undine.lock](../guide/libraries.ja.md#undinelock))。
undine.lock を作ったコマンドは `created undine.lock (format N)` と表示します。依存関係を示す[パッケージ](../guide/libraries.ja.md#packages)や、
自身の名前以外で追加するパッケージには format 2 が必要です: format 1 の lock では、`lib add`、`lib update`、`lib lock` はそれを
`needs lock format 2: run python -m undine lib lock PROJECT --format 2 first; nothing was changed` として拒否します。

<a id="restarting-the-server"></a>
## サーバーの再起動

Undine を再起動しても(変更を反映するための `./scripts/restart.sh`、Ctrl+C して起動し直す、`kill -9` でも)作業は失われません。
サーバーの端末や SSH のセッションを閉じたとき(SIGHUP)も、Ctrl+C や SIGTERM と同じように止まります。

- **走っているシミュレーションは続きます。** ngspice は自分のセッション(プロセスグループ)で走るので、サーバーと一緒には止まりません(サーバーの
  端末での Ctrl+C も届きません)。同じプロジェクトルートで次に起動したサーバーが、ngspice がまだ走っている実行を引き継ぎます。
  その実行は `UNDINE_SIM_JOBS` の枠を 1 つ使い、時間の上限は開始時から数え、`cancel_job` で(それが起動したものと一緒に)止められ、終われば通常の実行と同じく
  仕上げられます(ログ、raw ファイル、測定値を読み、`done` か `failed`。`wait_for job:<id>` などで待っている側にも伝わります)。
  サーバーが動いていない間に ngspice が終わった実行は、次に読まれたときに結果を回収します。引き継ぎには Linux(`/proc`)が
  必要です。それ以外の環境では、これまでどおりサーバーの ngspice はサーバーが止まるときに一緒に終わります(`kill -9` の後は終わらず、
  結果を回収するサーバーもありません)。
- **待っているシミュレーションも順番どおり続きます**(`<root>/sim-queue.jsonl`)。
- **実行中の呼び出しは切られません。** サーバーに停止が求められると、待つ呼び出し(`wait_for`、`run_simulation` の `wait_s`、
  `check_specs`、`sweep`、`run_checks`、`extract_parasitics`)はその時点の内容ですぐに答えます(`wait_for` は `"stopping": true` と、
  実行が続くのか `--stop-jobs` で止められたのかを書いた note。待っていた DRC、LVS、抽出、RTL、LibreLane のジョブはサーバーと一緒に
  終わり、`ended` に入ります)。そのためサーバーは数秒で止まります。止まった後でもう一度待ち、終わったものは実行し直してください。
  `run_checks` と `extract_parasitics` も `"stopping": true` を返します。これらのチェックはサーバーと一緒に終わる(止まる間は新しく
  始めない)ので、サーバーが戻ってからもう一度呼んでください。
- **どのサーバーも終わらせられない実行**(ngspice が強制終了された、異常終了した、マシンが再起動した)は、理由とともに
  `interrupted` になります。実行し直してください。止まったサーバーが終えられなかった DRC、LVS、抽出、RTL、LibreLane の実行も
  同じです。引き継ぐのはシミュレーションだけです。それ以外の実行は、サーバーに停止が求められた時点で終わらせます(すぐに
  `interrupted` になるので、もう応答している次のサーバーは、そのチェックを使い回さずに新しく実行します)。新しい実行も始めません
  (サーバーが止まるところだと答えます。戻ってから実行し直してください)。強制終了されたサーバー
  (`kill -9`、異常終了)はそれができないので、次のサーバーがその実行を見た時点で残っているツールを止めます(実行のステータスに
  ツールのプロセスを記録しています)。`cancel_job` でも止められます。
- **エージェントのセッションは保たれます。** MCP のセッションは再起動の後も、同じ変更セット、同じ書き込みロックの持ち主、自分の
  ジョブのまま続きます(`<root>/mcp-sessions.json`。30 日使われなかったセッションは忘れます)。人が止めたエージェントは止まったまま
  です。サーバーがセッションをもう知らないときは、シェルと Python のクライアントが新しいセッションを始め、開いていた変更セットを
  そこで続けます。サーバーの再起動中に断られた呼び出し(接続拒否、プロキシの 503)は、これらのクライアントと `mcp-stdio` が
  `UNDINE_RESTART_WAIT_S`(120 秒)まで同じリクエスト ID で送り直すので、書き込みが二重になることはありません。`--ssh` でも
  同じです(転送が接続を受けてから閉じるので、二度送っても害のない呼び出しは、転送越しにサーバーが応答するまで待ちます)。
  サーバーが止まっている間に実行した `undine call` も、その `--session` にそのサーバーとのセッションがあれば戻るまで待ちます
  (新しいセッション名なら、Undine が動いていないとすぐに伝えます)。1 つの `--session` を共有するエージェント(それぞれ
  `agent=NAME`)は、セッションファイルの中で互いの変更セットを消し合いません。名前付きの `--session` はその名前のエージェントです。
  この版より前に(名前なしで)変更セットを開いたセッションは、次の呼び出しでその名前のまま続け、書き込みのロックも引き継ぎます。
  これは一度だけで、そのセッションが後で `agent=""` で開いた変更セットは、名前なしのエージェントのものです。
  このバージョンより前の Undine からの最初の再起動では、変更セットの中でシミュレーションがまだ走っているセッションを、そのジョブから、その変更セットを開いた状態で
  復元します。それ以外のエージェントは変更セットを開き直してください(`open_changeset id=...`。`no job` の答えには、その
  ジョブを持つ変更セットが書かれます)。

1 つのプロジェクトルートのシミュレーションを扱い、セッションを保存するのは一度に 1 つのサーバーです(`<root>/sim-jobs.lock` を
持つサーバー)。その間に同じルートで起動した 2 つ目のサーバー(前のサーバーがまだ止まりきっていないときの次のサーバー、または
余分なサーバー)は自分の実行を走らせ(`<root>/sim-queue-<id>.jsonl` に記録)、ほかの実行は 1 つ目がいなくなってから引き継ぎます。
2 つ目が先に止まった場合は、残した実行を 1 つ目が数秒のうちに引き継ぎます。止まるサーバーは、ちょうど順番が来た実行を先に
始めさせてから手放すので、次のサーバーが同じ実行を二度始めることはありません。このバージョンより前の Undine が始めた実行はプロセスを記録していないので、
ディレクトリとコマンドラインで見つけ、そのサーバーがいなくなってから引き継ぎます(それまではそのサーバー自身が仕上げます)。
そのようなサーバーで待っていた実行は `interrupted` になります。

シミュレーションも止めるには、サーバーを `--stop-jobs` 付きで起動します。止まるときに、待っている実行は取り消され、走っている
ngspice はそれが起動したものと一緒に終了させます。1 つの実行は `cancel_job` か、シミュレーションパネルの **キャンセル** で止めます。サーバーが動いていない間に
走り続けているシミュレーションは、サーバーが引き継ぐまで時間の上限がかかりません。

<a id="configuration-environment"></a>
## 設定(環境変数)

| 変数 | 既定値 | 用途 |
|---|---|---|
| `UNDINE_ROOT` | `~/undine-projects` | プロジェクトのルート(サンプルのスクリプトも読みます) |
| `PDK_ROOT` | | 追加の PDK のルート。`~/.ciel` と `~/.volare` より先に探します。`ciel` のインストール先でもあります([PDK](../guide/pdks.ja.md#where-undine-looks-for-pdks)) |
| `UNDINE_TOOLS` | `pixi run` の中と、pixi 環境の `mcp-stdio` が起動したサーバーでは pixi 環境。未設定ならサーバー自身の環境(pixi、conda、venv)、次に `~/undine-tools` | ngspice、Xschem、Netgen、Magic を `PATH` より先に探す場所(`bin/`) |
| `UNDINE_PCELL_PYTHON` | `.pixi/envs/pcell/bin/python` | sky130 と IHP の PCell 生成を動かす Python(kfactory ベースの gdsfactory 8.x) |
| `UNDINE_PCELL_GF180_PYTHON` | `.pixi/envs/pcell-gf180/bin/python` | GF180MCU の PCell 生成を動かす Python(gdsfactory 7.9) |
| `ANTHROPIC_API_KEY`(または `ANTHROPIC_AUTH_TOKEN`) | | クラウドのエージェント |
| `UNDINE_LLM_SERVER_URL` / `UNDINE_LLM_SERVER_KEY` | `http://127.0.0.1:11434/v1`(Ollama) | EDA-server のエージェント |
| `UNDINE_LLM_POLICY` | `both` | `--llm-policy` と同じ |
| `UNDINE_MCP` | オフ | `--mcp` と同じ |
| `UNDINE_ENV`、`UNDINE_LOG`、`PORT` | `~/.undine/env`、`/tmp/undine.log`、`8700` | `scripts/restart.sh`: 読み込む秘密情報のファイル、ログファイル、ポート |
| `UNDINE_AGENT_MAX_WRITES` | なし | エージェントが 1 つの changeset で行える編集の上限(任意) |
| `UNDINE_SIM_JOBS` | コア数から 2 を引いた数 | サーバーが同時に走らせるシミュレーション(ngspice)の数。それ以外は順番に待ちます(`queued`、待ち順は `queue_position`) |
| `UNDINE_SIM_THREADS` | `1` | シミュレーション 1 つあたりの ngspice のスレッド数(`num_threads`、`OMP_NUM_THREADS`)。`0` で ngspice 自身の設定のまま(8 に設定したビルドがあり、共有のマシンを遅くします) |
| `UNDINE_SIM_FULL_MODELS` | 無効 | `1` にすると、シミュレーションは PDK のモデルライブラリを、ネットリストが使うものだけに縮小したコピーではなく全体で読みます([PDK のモデル](../guide/verification.md#pdk-models-in-a-simulation)) |
| `UNDINE_CACHE` | `$XDG_CACHE_HOME/undine`(`~/.cache/undine`) | 縮小したモデルライブラリ(`models/`)の置き場所。ライブラリのファイルが変わると作り直し、30 日使われなければ消します。コンパイルした Verilog-A モデルにはもう使いません。それはストア(`build/`。`UNDINE_STORE` を参照)に置きます。以前の Undine がここの `osdi/<PDK の id>/` にコンパイルしたモデルは、`./setup.sh osdi` がストアに移すまで、ここでも見つけます |
| `UNDINE_SIM_TIMEOUT`、`UNDINE_SIM_TIMEOUT_MAX` | `3600`、`43200` | 呼び出し側が `time_limit_s` を指定しないときにシミュレーションが走れる秒数と、指定できる最大の秒数。超えると ngspice を止めます |
| `UNDINE_LIBRELANE` | PATH 上の `librelane`、なければ `nix-shell ~/librelane --run` | LibreLane の実行方法。実行ファイル、または `--run` で終わるラッパー(例: `nix-shell /path/to/librelane --run`) |
| `UNDINE_HOME` | `~/.undine` | ユーザーごとのファイル: UI で追加した接続(`connections.json`、キーを含む)、起動役が起動したサーバーのログ、[ストア](data.ja.md#the-store) |
| `UNDINE_STORE` | `$UNDINE_HOME/store` | ストアだけの場所: 依存関係のファイル、残した git リポジトリ、PDK のハッシュ、コンパイルした Verilog-A モデル([ストア](data.ja.md#the-store)) |
| `UNDINE_STORE_LINK` | `link` | `copy`: 依存関係をストアへのハードリンクではなく読み取り専用のコピーで入れる |
| `UNDINE_OFFLINE` | オフ | `1`: `lib sync` と HTTP API の sync は取得しない(`lib sync --offline` と同じ) |
| `UNDINE_CIEL` | Undine の Python の隣の `ciel`、なければ `PATH` | `pdk fetch` と `pdk enable` が動かす ciel(ファイルでないパスなら、どれも動かさない) |
| `UNDINE_FETCH_MAX` | `1073741824`(1 GiB) | 1 つの依存関係のファイルの合計の上限(バイト。ファイルは 100 000 個まで)。依存関係やインデックスの 1 回の取得で受け取る量の上限でもある |
| `UNDINE_PKG_FILE_MAX` | `52428800`(50 MB) | パッケージの 1 つのファイルの上限(バイト): `pkg check` はそれより大きいファイルを問題として報告する |
| `UNDINE_PKG_CHECK_JOBS` | コア数の半分、4 まで | `pkg check` が同時に動かす DRC / LVS のジョブ(`--jobs` が優先) |
| `UNDINE_PKG_CHECK_TIMEOUT` | `21600`(6 時間) | `pkg check` の実行全体にかけてよい秒数(`--timeout` が優先): 過ぎるとまだ動いているものを止め、報告は incomplete になる |
| `UNDINE_URL`、`UNDINE_UI_URL`、`UNDINE_OPEN` | `http://127.0.0.1:8700`、サーバー自身、既定のブラウザ | `mcp-stdio`: 使う(または起動する)サーバー、レビューを開く場所、それを開くコマンド(`{url}` が置き換わる) |
| `UNDINE_SSH`、`UNDINE_MCP_TOKEN` | なし、`<プロジェクトのルート>/mcp-token` から読む | `mcp-stdio`: Undine が動くホスト(`--ssh` と同じ)、読む代わりに使うトークン |
| `UNDINE_RESTART_WAIT_S` | `120` | `undine call`、Python クライアント、`mcp-stdio`: サーバーの再起動中に断られた呼び出し(接続拒否、プロキシの 503)を送り直し続ける秒数([サーバーの再起動](#restarting-the-server)) |
| `UNDINE_CLI_SESSIONS` | `~/.undine/cli-sessions.json` | `undine call`、`undine session`: シェルのセッション(サーバーと `--session` の名前ごと)を呼び出しの間で保つファイル。並んで動くエージェントは、それぞれ別に持てます([スクリプトとシェル](../guide/assistant.ja.md#scripts-and-the-shell)) |
| `UNDINE_MAX_CHARS` | `25000` | `undine call`: 表示する結果の文字数。中を縮め、正しい JSON のまま(`--max-chars` と同じ。0 で全部。[長い結果](../guide/assistant.md#long-results)) |
