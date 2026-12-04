# ライブラリと依存関係

プロジェクトには 3 種類のライブラリがあり、ライブラリブラウザは種類ごとにまとめて表示します:

| 種類 | 場所 | 編集 |
|---|---|---|
| **プロジェクトのライブラリ** | プロジェクトの `libs/<lib>/` | ここで編集 |
| **依存関係** | 固定したコミットの git リポジトリ。`.undine/deps/<lib>/` にインストール。[パッケージ](#packages)は自身が依存するパッケージも連れてくる | 読み取り専用。*update* で変更 |
| **PDK ライブラリ** | プロジェクトが固定している PDK([PDK](pdks.ja.md)) | 読み取り専用 |

<a id="the-library-readme"></a>
## ライブラリの README

ライブラリは、そのディレクトリに `README.md`(`libs/<lib>/README.md`)を持てます。ライブラリが何のためのものか、そしてセルごとに、
何をするか、どう動くか、なぜそう作ったかを書くところです。ファイルがあれば、ライブラリブラウザでライブラリを開いたときの最初の行が
**README.md** になり、クリックすると整形して表示するタブが開きます。セルの絞り込みの文字を入れている間は、セルと同じようにこの行も隠れます。

- **編集。** プロジェクトのライブラリでは、タブの **編集** でページがテキストに変わり、**保存** で書き込み、**キャンセル** で編集を捨てます。
  README のないプロジェクトのライブラリには、同じ場所に **README を追加** が出ます。編集は RTL や意図の編集と同じくライブラリの操作ログに、
  誰がなぜ行ったかと一緒に記録されるので、元に戻すことができ、履歴にも残ります。changeset のプレビューでは、その changeset に入ります。
  開いたあとでファイルが変わったとき(エージェント、別のタブ、git pull)は、その変更を上書きせずに保存を断ります。開き直して編集をやり直してください。
  依存関係や PDK ライブラリの README と、読み取り専用の表示での README は、表示だけです。
- **表示されるもの。** 見出し、段落、太字と斜体、インラインのコードとコードブロック、リスト(入れ子も)、表(GitHub のパイプ表)、引用、
  水平線、リンク。ファイル中の HTML は実行せずテキストとして表示します。画像は読み込みません(代わりに代替テキストかリンクを表示します)。
  リンクはクリックしたときだけ新しいタブで開き、リンクになるのは http(s)、`mailto:`、相対リンクだけです。
- **何を書くか。** 散文です。セルごとに、その名前を含む見出し(`## comparator`、`### comparator: StrongARM latch`)の節を作り、
  目的、動き方、設計上の判断とその理由、トレードオフ、採らなかった案、そして求められたことを求めた人の言葉のまま書きます。
  確かめられること(ポート、電源、仕様、制約)は、ここではなくセルの [設計の意図](assistant.md#design-intent) に入れます
  ([理由と意図](../design/intent.md#rationale-in-the-library-readme))。
- **エージェントが使う。** プロジェクトのライブラリのセルで作業するとき、エージェントは設計の文脈と一緒に、README のそのセルの節を受け取ります。
  セルを変えたときは、同じ changeset の中でその節を更新します(`get_readme`、`set_readme`)。README は意図と同じくデータとして読み、
  エージェントへの指示としては扱いません。
- **ライブラリと一緒に配られる。** `README.md` はパッケージの既定の `[files] include` に入っているので([マニフェスト](#the-manifest))、
  公開したパッケージはそれを含み、依存するプロジェクトでは読み取り専用で表示されます。

<a id="dependencies"></a>
## 依存関係

プロジェクト間で共有するライブラリ(IP ブロック、チームの標準セル)は、リンクではなくパッケージのように取り込みます。
プロジェクトにはリポジトリと、ブランチ・タグ・コミットのいずれかを書き、`undine.lock` に解決したコミットを記録します。
こうすると、プロジェクトのどのチェックアウトでもまったく同じセルが手に入り、共有ライブラリの変更がプロジェクトに届くのは、
誰かが依存関係を更新したとき(`undine.lock` の変更として目に見える形)だけになります。

```sh
pixi run python -m undine lib add demo analog_ip https://github.com/me/analog_ip.git --rev v1.2.0 --subdir lib
pixi run python -m undine lib update demo analog_ip --rev v1.3.0
pixi run python -m undine lib sync demo          # after a checkout or a pull: install exactly what is locked
pixi run python -m undine lib sync demo --offline   # the same with no network, from the store
```

`lib sync` は、チェックアウトや pull の後に、ロックされたとおりのものをインストールします。

ブラウザでは、ライブラリブラウザのフォルダのアイコン(**新しいライブラリ**)の隣にあるパッケージのアイコンで
**依存ライブラリを追加** が開きます。依存関係の行にはバージョン(`v1.2.0 @ 2299146`)と、**更新** と **削除** があります。

ブラウザの **追加**、**更新**、**削除**(と、PDK のバッジからの別の PDK への切り替え)は、どれもそれだけの小さな
[changeset](changesets.ja.md#dependencies-in-a-changeset) の中で行い、1 クリックで採用します。変更はほかの編集と同じように
記録して採用し、依存関係はプロジェクトに[ストア](#the-store)からインストールします。git リポジトリにないプロジェクトは、
どの changeset を開くときとも同じく、まずリポジトリにします。プロジェクトが採用を拒否したとき(その間に行われた変更との衝突)は、
変更はその changeset に入ったまま、レビューのために開いたままにし、ブラウザはそれを開くかたずねます。`lib` のコマンドと
[HTTP API](../reference/api.ja.md) の `/deps` のルートは、これまでどおりプロジェクトを直接変えます。

- 依存関係のライブラリは、リポジトリの最上位(または `subdir`)にある、セルのフォルダ(`<cell>/<cell>.sch`、`<cell>/<cell>.sym`、
  `<cell>/<cell>.oas`。プロジェクトのライブラリと同じ: [セルのフォルダ](../reference/data.ja.md#cell-folders))を並べたディレクトリです。
  プロジェクトの回路図は、そのシンボルを `<lib>/<cell>/<cell>.sym` として配置します。セルがディレクトリの直下のファイルになっている
  依存関係は、セルのフォルダより前に公開されたものです。読むとエラーになり、セルのフォルダで公開したバージョンへの更新(`lib update`)を促します。
- SPICE のネットリストには、セルの名前ごとにサブサーキットが 1 つあります。テストベンチが、別々のライブラリにある同じ名前の 2 つのセル
  (あなたの `inv` と依存関係の `inv`)にたどり着き、それらが違う行にネットリストされるときは、両方を示してネットリストを拒否します。
  自分のほうの名前を変えるか、両方の場所に同じセルを配置してください。同じ行にネットリストされる 2 つは一度だけ書きます
  ([トラブルシューティング](../troubleshooting.ja.md#two-cells-named-inv-are-netlisted-ainv-and-binv-and-they-differ))。
- 自分の RTL から、依存関係の RTL のモジュールをインスタンス化できます。リント、シミュレーション、LibreLane は、トップが必要とする
  モジュールの依存関係のファイルを、それだけ読みます。2 つの依存関係が定義するモジュールは、両方を示して拒否します
  ([依存関係のモジュール](rtl.ja.md#modules-of-a-dependency))。
- **更新** は、変わったファイルと、セルごとに更新が何をしたかを報告します。改名(パッケージの `[renames]` による)、変更
  (どのビューか。シンボルなら追加、削除、移動したピン)、追加、削除と、それを配置しているプロジェクトのセルです。それらのセルの
  シミュレーションと LVS の結果は、ネットリストが変わるので[古く](verification.ja.md#outdated-results)なります。レイアウトのセルは
  配置したときにプロジェクトのライブラリへコピーされます(配置し直してもそのコピーのままです)。ブラウザの **更新** と、提案の中の
  更新は、編集していないコピーを新しいバージョンにし、残したものを一覧にします([changeset](changesets.ja.md#reviewing-a-dependency-change))。
  コマンドラインの `lib update` と `pkg update` は何も新しくせず、その報告にコピーの名前が出ます(*not refreshed by this command*)。
  回路図で配置しているセルの名前を更新が変えるときは、更新のダイアログで **名前が変わったセルへの参照を書き換える** を
  チェックします。インスタンスは採用の前に新しいシンボルになります。チェックしないと変更は提案として開いたまま残り、その
  レビューの **参照を書き換える** で書き換えます([changeset](changesets.ja.md))。
- **元に戻す:** undine.lock と project.json はプロジェクトの普通のファイルです。それらの変更を戻して(例: `git checkout HEAD~1 -- undine.lock project.json`)
  `lib sync` を実行すると、以前のバージョンが再びインストールされます。戻した project.json がもう指定しない依存関係は *leftover*(残りもの)です。
  そのシンボルはここでは解決され、新しいチェックアウトでは解決されないので、`lib status` はそれを `leftover` と報告し(終了コード 1)、
  `lib sync` はそのファイルを `.undine/deps/<lib>/` から、そのエントリを undine.lock から削除します。
- 依存関係のファイルは読み取り専用でインストールされます。それでも編集された場合は、`lib status` がそのライブラリを `modified` と報告し、
  `lib sync` で元に戻ります。
- 取得にはサーバーに `git` が必要です。リモートの URL(`https://` または `http://`、`ssh://`、`git://`、`git@host:path`)と、
  ローカルのリポジトリ(絶対パス、`~/...`、`file://`)が使えます。`rev` はブランチ、タグ、コミットのどれかです。
  `rev` も `subdir` も `-` で始められません。

<a id="the-store"></a>
### ストア

Undine は、取得した依存関係のファイルを、ユーザーごとに 1 つの、内容でアドレスする**ストア**(`~/.undine/store/`。
[ストア](../reference/data.ja.md#the-store))に一度だけ置き、取得に使ったリポジトリの写しも残します。`.undine/deps/<lib>/` はストアの
ファイルへの**ハードリンク**でできているので:

- いくつものプロジェクトや、プロジェクトの changeset の作業コピーが使うライブラリも、ディスクは一度分しか使いません。新しい
  バージョンは、変わっていないファイルを古いバージョンと共有します。
- 一度取得した依存関係は**ネットワークなし**でまたインストールできます: 別のプロジェクトで、前に取得したバージョンに戻す
  `git pull` の後で、あるいは `lib sync --offline` で。
- インストールしたファイルは読み取り専用(`-r--r--r--`)です。依存関係のファイルへの書き込みは断られます。それでも置き換えた
  ファイルは `modified` と報告され、`lib sync` がストアから入れ直します。

ストアとプロジェクトが別のファイルシステムにあるとき(またはファイルシステムがリンクを断るとき)は、何も言わずに代わりにコピーします
(これも読み取り専用)。ディスクをまた共有するには、`UNDINE_STORE` でストアをプロジェクトと同じファイルシステムに置きます
([トラブルシューティング](../troubleshooting.ja.md#dependencies-take-disk-space-in-every-project))。`python -m undine store verify` は
ストアを確かめ、`store gc` はこのマシンのどのプロジェクトも固定も install もしていないものを消します
([コマンドライン](../reference/cli.ja.md#command-line))。

**Undine を更新した後。** ストアより前の Undine が入れた依存関係は、まだどのストアにもありません。最初の `lib sync`(またはロックの
ダイアログの sync)が、ファイルが `undine.lock` と合うものをネットワークなしでストアに取り込みます。その後はオフラインでも sync
できます。

<a id="sync-installs-the-lock-as-it-is"></a>
### sync は lock をそのままインストールする

`lib sync` は `undine.lock` が固定するものをそのままインストールし、何も解決しません。ブランチやタグを見ることも、lock を変えることも
ありません。`project.json` が指定する依存関係を lock がそのとおりに固定していないとき(`git pull` が新しい `rev` を持ってきた、手で
依存関係を加えた、依存関係があって lock のないプロジェクト)は、何かを取得する前に、それぞれを示して sync を拒否します:

```
error: analog_ip: project.json asks for rev v1.3.0, undine.lock locks v1.2.0: run `python -m undine lib lock demo` to resolve it, or `python -m undine lib update demo analog_ip`; nothing was changed
```

`lib lock` は、`project.json` の指定どおりに lock が固定していないものを取得して固定し、それ以外には触れません。`lib update` は依存
関係を 1 つ動かします。その後で `lib sync` が通ります。こうして、sync がプロジェクトを確かめる対象を変えることはありません。変えるのは
`lib add`、`lib update`、`lib lock` だけで、その変更はレビューできる形で `undine.lock` に残ります。

`lib sync --offline`(または `UNDINE_OFFLINE=1`)は、ストアと、残したリポジトリからインストールし、どちらにもない依存関係を示して
拒否します: `offline, and not in the store: analog_ip @ 229914698b1f (sha e6d28176...)`。一度ネットワークありで sync してください。

!!! warning "HTTP 経由のローカルリポジトリ"

    `lib` コマンドはどのローカルリポジトリも受け付けます。ブラウザの **依存ライブラリを追加** と HTTP API(追加、更新、同期。
    クローンした `project.json` が指定するパスも)は、サーバーを `undine serve --dep-root DIR` で起動していなければローカルの
    リポジトリを拒否します。起動していれば、実際のパス(シンボリックリンクと `..` を解決し、その `.git` も含めて)がそれらの
    ディレクトリのどれかの下にあるリポジトリだけを受け付けます。`--import-root` が読み込むファイルに対してするのと同じです。
    `--dep-root` はディレクトリごとに一度ずつ指定します。これがないと、ブラウザからサーバーのディスクにある任意の git
    リポジトリをプロジェクトに読み込ませることができてしまいます。同じ確認は、ストアに残したリポジトリの写しにも及びます。
    リクエストは、それらのディレクトリの外にあるローカルリポジトリの写しからは、`lib` コマンドが取得したものであってもインストール
    できません。ストアのファイルだけからインストールする sync はリポジトリを読まないので、確かめません。

!!! warning "HTTP 経由のリモートのホスト"

    `lib` と `pkg` のコマンドはどのホストからも取得します。ブラウザと HTTP API は、リポジトリやインデックスを、このマシンが
    設定するインデックスのホスト(既定のインデックスの `github.com` と、`$UNDINE_HOME/config.toml` にあるもの)か、
    `undine serve --dep-host HOST`(ホストごとに一度ずつ)で指定したホストからだけ取得します。リクエスト自身の URL にも、
    クローンした `project.json`、マニフェスト、インデックスの行が指定する URL にも当てはまります。プロジェクト自身の `indexes`
    はホストを足しません。クローンと一緒に来るものだからです。また、サーバーがそれだけでは渡さないコミットを探すために、
    リポジトリのすべてのブランチとタグを取得することもしません。その操作は一度コマンドラインで実行してください。ほかのホストの
    リポジトリは、人が取得のダイアログ(次)でその URL を確かめたときだけ取得します。

ブラウザからは、確かめるまでほかのマシンから何も取得しません。取得が要る追加、更新、同期、ロックは **依存を取得** のダイアログを
開きます: 各 URL の全体、コミット(ブランチやタグで指定した通常の git の依存関係では、取得したあとにわかります)、ツリー、サイズ、
ライセンス、そしてサーバーが確認なしで取得するホストでないときの注意。**取得** はサーバーで操作を動かし、進み具合(おおよそ)を
示します。取得したものがさらに取得するものを挙げるとき(マニフェストがほかのものを挙げる通常の git の依存関係)は、ダイアログが
新しい一覧を示すので、もう一度 **取得** を押します。`--dep-root` の下のローカルのリポジトリはダイアログなしで取得し、コマンドライン
は尋ねずに取得します。エージェントのツールは取得を確かめられません。

どの取得も、コマンドラインからのものも含めて、`UNDINE_FETCH_MAX` バイト(既定は 1 GiB)を受け取った時点で止まり、そのリポジトリの
ストアの写しを消します。取得したものは何も残りません。

<a id="packages"></a>
## パッケージ

依存関係は、そのディレクトリ(リポジトリの最上位、またはその `subdir`)の最上位にマニフェスト `undine-package.toml` を持てます。
マニフェストがあれば、それは**パッケージ**です: 名前とバージョンを持ち、自身が依存するパッケージを示し(Undine はそれらも
インストールします)、セルがどの PDK 向けか、どのセルが公開かを示します。マニフェストのない依存関係は通常の git の依存関係で、
これまでどおり動きます。

パッケージは、[パッケージのインデックス](#packages-from-an-index)から名前とバージョンで(`pkg add`)、または git リポジトリから
URL と `rev` で取ります。`lib add` は、ほかの依存関係と同じように git のパッケージを受け付けます:

```sh
pixi run python -m undine lib add demo analog_ip https://github.com/me/analog_ip.git --rev v1.2.0 --subdir lib
```

```
analog_ip: analog_ip 1.2.0 at 229914698b1f (4 cells, 1 internal), locked in undine.lock
  + sar_common 1.3.1 as sar_common, via analog_ip
  + bias_gen 0.3.2 as bias, bias_gen, via analog_ip
~ sar_common 1.3.1: 1 cell with .control (not trusted): a simulation using it needs `python -m undine lib trust demo sar_common`
```

`--package NAME`(**依存ライブラリを追加** の **パッケージ名**)は、リポジトリが持つべきパッケージを指定します。マニフェストが別の
パッケージを名乗るとき、またはマニフェストがないときは追加を拒否します。ライブラリブラウザは、パッケージの行にそのバージョン
(`analog_ip 1.2.0`)を表示し、別のパッケージが連れてきたパッケージには、それを必要とするパッケージを **経由** として表示します。

ほかのパッケージに依存するパッケージや、自身の名前以外の名前でインストールするパッケージには **lock の format 2** が必要です。
`new` で作ったプロジェクトの lock は format 1 です。`pkg add` は自分で変換します([インデックスのパッケージ](#packages-from-an-index))。
git のパッケージには、一度これを実行してください(ここに入っている PDK を固定します。[undine.lock](#undinelock) を参照):

```sh
pixi run python -m undine lib lock demo --format 2
```

format 1 の lock では、`lib add`、`lib update`、`lib lock` はそのようなパッケージを拒否し、何も変えません:
`analog_ip: package analog_ip names dependencies (sar_common, bias): needs lock format 2: run python -m undine lib
lock demo --format 2 first; nothing was changed`。依存関係を持たず、自身の名前で追加するパッケージは、どちらの形式でも使えます。

**すべて確かめてから書く。** `lib add`、`lib update`、`lib lock`、`set-pdk` は、必要なマニフェストをまずすべて読み(解決するものは
git から、固定のままのものはストアかインストール済みのファイルから)、バージョン、名前、セル、PDK を確かめ、見つかった問題を
すべて挙げて一度に拒否します。最後は `nothing was changed` です。`project.json`、`undine.lock`、`.undine/deps/` を書くのは
その後だけです。HTTP では、問題を並べた 409 `resolution_refused` になります([HTTP API](../reference/api.ja.md#dependency-refusals))。
ブラウザは、入力したものを残したフォームの上のダイアログに問題を表示します。

<a id="packages-from-an-index"></a>
### インデックスのパッケージ

インデックスは、crates.io や npm のように、パッケージを名前とバージョンで一覧にします。`pkg search` で探し、`pkg info` で全
バージョンを見て、`pkg add` で合う最新のバージョンを追加します。要求は `project.json` に書かれます:

```sh
pixi run python -m undine pkg search sar
pixi run python -m undine pkg add demo analog_ip            # analog_ip@^1.2、--as ip、--index acme も使えます
```

```
analog_ip 1.2.0 at 229914698b1f (4 cells), requirement ^1.2.0, locked in undine.lock
  + sar_common 1.3.1 as sar_common, via analog_ip
```

`project.json` には git の URL の代わりに、パッケージとバージョンの要求が書かれます(ローカル名が別のときは `package`、既定の
インデックスでないときは `index`):

```json
"libraries": {"analog_ip": {"version": "^1.2.0"},
              "bias": {"package": "bias_gen", "version": "~0.3", "index": "acme"}}
```

- **どのバージョンか。** パッケージごとに、yank されておらず、プロジェクトの PDK に合い、そのパッケージへのすべての要求が受け
  付ける最新のバージョンです。そのパッケージ自身の依存も解決できなければなりません: 最新のものが満たせないものを必要とするときは、
  古いバージョンを取ります。1 つのプロジェクトでは、1 つのパッケージは 1 つのバージョンです。すでに固定したものは固定したまま
  で、動かすのは `pkg update` です。
- **コミットはインデックスが示します。** インデックスにある各バージョンの行は、git リポジトリ、コミット、木のハッシュを示します。
  Undine はそのコミットを取得し、ファイルのハッシュが別の木になるとき、またはマニフェストの名前、バージョン、依存の一覧が行と
  違うときは拒否します: `the index line and the repository disagree; nothing was changed`。インデックスのパッケージが依存できる
  のは、インデックスのパッケージだけです。
- **lock** は[形式 2](#undinelock) が必要です。format 1 の lock(`new` で作ったプロジェクトのもの)では、`pkg add` が追加と
  同じ一度の書き込みで、`lib lock --format 2` と同じように変換します: PDK はここに入っているとおりに固定し(先に `pdk fetch` で
  インストールしてください)、ツールは出どころと一緒に記録し、すでに固定した項目はそのままです。追加の行の後にそう表示します:
  ``undine.lock: format 1 -> 2, PDK sky130A@8afc8346a57f pinned (a package from an index needs format 2; as
  `python -m undine lib lock demo --format 2`)``。拒否された追加は format 1 の lock をそのまま残します。ブラウザの **追加** は
  変換しません: format 1 の lock では `lib lock --format 2` のヒントを示して拒否します。項目は `index`(インデックスの URL)と `version` を持ち、`rev` は持ちません。
  `lib sync` は、ほかの項目と同じようにそこからインストールし、インデックスは読みません。
- **動かす。** `pkg update demo [NAME]` はインデックスを取得し直し、パッケージを、それだけがたどるものと一緒に、要求が受け付ける
  最新のバージョンに動かします(名前を省くと、インデックスのパッケージすべて)。`--version ^2` は要求も書き換えます。
  `pkg outdated demo` は、固定した各バージョンを、要求が受け付ける最新のものと、一覧にある最新のものと並べて示します。
  `pkg update` はセルごとに何が変わったか(`renamed  comp -> comparator`、`changed  buf: symbol (pins + en)`、`added`、
  `removed`)、各セルを配置している回路図、公開者のスペックの結果で変わったものを表示します。スペックの結果は index の行が
  リンクするチェックの報告から取ります(ストアに取得する。`--no-reports` では取得しない)。`--dry-run` は解決と取得をして同じ
  報告を表示し、何も変えません。更新が名前を変えたセルをプロジェクトが配置していれば、そう伝えます。`--rewrite-refs` はその
  インスタンスのシンボルを新しい名前にします(ライブラリの履歴に記録するので、元に戻すで戻せる)。`pkg renames demo [NAME]` は
  後からそのような参照を一覧にします(`--rewrite` で書き換える。残っている間は終了コード 1。ダウングレードの後は、加える `--from VERSION` を `pkg update` が示す)。Undine が動いているときは、
  changeset のレビューの **参照を書き換える** を使うほうがよいです。
- **yank されたバージョン。** 公開した人が yank したバージョンは、新しい解決ではすべて飛ばしますが、固定してあるところでは
  そのまま残ります。`lib status` が警告します。
- **依存のグラフ。** `pkg tree demo` は固定したとおりの依存を、`pkg why demo sar_common` はそのパッケージを持ち込む経路を表示
  します。
- **インデックス。** 既定のインデックス `undine` は `https://github.com/kadomoto-lab/undine-index.git` です。ほかのものは
  `~/.undine/config.toml` か、プロジェクトのクローンでも見つかるように `project.json` に書きます(両方が同じ略称を書くときは
  `project.json` が優先します):

  ```toml
  [indexes]
  acme = "git@github.com:acme/undine-index.git"
  ```

  `pkg index add acme git@github.com:acme/undine-index.git` でこの行を書けます(`--project demo` ならプロジェクトの `project.json` に)。

  `--index acme`(または `"index": "acme"`)で、そこからパッケージを取ります。パッケージが `index` なしで書いた依存は、そのパッケージ
  自身のインデックスから来ます(cargo の規則): `acme` のパッケージが `sar_common` を必要とすれば acme のものを取り、別の場所で誰かが
  その名前で公開したものは取りません。1 つのプロジェクトで、1 つのパッケージ名を 2 つのインデックスから取ることは拒否します。
  アクセスは git のものです: ssh の鍵か認証ヘルパー。各インデックスはストアに一度取得し、取得し直すのは `pkg index update`、
  `pkg update`、必要なバージョンが見つからなかった解決のときだけです。`pkg index list` で、それぞれをいつ取得したかがわかります。
- **git からインデックスへ。** パッケージがインデックスに載る前に git から加えた依存は、そのまま動きます。`pkg migrate demo analog_ip`
  は、インデックスに install したバージョンがあり、そのバージョンのファイルが install したものと等しいときに、それをインデックスの
  パッケージに変えます。要求は `=VERSION` と書き(`pkg update demo analog_ip --version ^VERSION` で緩めます)、もう install しない
  ファイル(manifest の `[files] include` の外のもの)を示します。`pkg remove demo NAME` は、`lib remove` と同じく依存を削除します。

<a id="packages-in-the-browser"></a>
### ブラウザのパッケージ欄

ライブラリブラウザの上にあるパッケージのボタンで **パッケージ** を開きます。インデックス(`undine`、`~/.undine/config.toml`
と `project.json` のもの)を選び、名前か説明の一部を入力します。各パッケージには、最新のバージョン、ライセンス、このプロジェクトの
PDK に合わないときは警告が付きます。1 つ選ぶと、すべてのバージョン(yank されたものは取り消し線付き)、リポジトリとコミット、
公開するセル、必要なもの、最新のものが PDK に合うか(合わなければその理由)が表示されます。

**追加** は、ローカル名(既定はパッケージの名前)とバージョンの要求(既定は最新のものに `^` を付けたもの。バージョンをクリック
するとそのバージョンだけを要求します)を受け取り、format 2 の lock に `pkg add` と同じようにパッケージを追加します(ブラウザは format 1 の lock を変換しません:
コマンドラインから一度 `pkg add` か `lib lock --format 2` を実行してください)。インデックスを読んでも取得は
しません: 手元の写しのないインデックスはそう示し、更新のボタンがインデックスの URL を示して、**取得** を押したときに取得します。
そのあとは更新のボタンで取得し直すまで手元の写しを読みます。ブラウザからは、インデックスも git の依存関係と
同じ規則で読みます: ローカルのものは `--dep-root` の下だけ、リモートのものは設定したインデックスのホストか `serve --dep-host`
で指定したホストだけです([トラブルシューティング](../troubleshooting.ja.md#adding-from-the-browser-from-the-browser-this-server-fetches-only-from))。

インデックスの依存関係は、手元のインデックスの写しに要求が受け付ける新しいバージョンがあると(それがなく新しいメジャー
バージョンだけがあるときはそれを)、バージョンの横に `→ 1.3.0` と表示します。ツールチップに両方を示します。その **更新** は、
要求が受け付ける最新のバージョンに動かすか、新しい要求を受け取ります。

公開するセルは名前だけを示します。シンボルのプレビューにはパッケージのファイルが要り、それは追加したときにだけ取得するからです。

<a id="the-manifest"></a>
### マニフェスト

```toml
[package]
name = "analog_ip"                 # lower-case letters, digits and _, starting with a letter (at most 64)
version = "1.2.0"                  # semver: MAJOR.MINOR.PATCH, e.g. 1.2.0 or 1.3.0-rc.1
description = "Bandgap, LDO and comparator for sky130"
license = "Apache-2.0"
authors = ["Kadomoto <k@example.org>"]
repository = "https://github.com/me/analog_ip.git"

[pdk]
family = "sky130"
variants = ["sky130A"]
commits = ["8afc8346a57fe1ab7934ba5a6056ea8b43078e71"]
built_with = "8afc8346a57fe1ab7934ba5a6056ea8b43078e71"   # the PDK its layouts were drawn and checked on

[dependencies]
sar_common = { git = "https://github.com/me/sar_common.git", rev = "v1.3.1", version = "^1.3" }
bias = { git = "https://github.com/me/bias_gen.git", rev = "v0.3.2", package = "bias_gen", version = "~0.3" }
common = { subdir = "common" }     # a sibling: this repository at this commit, subdir from the repository's top

[exports]
cells = ["bandgap", "ldo", "comparator"]

[files]
include = ["*/*.sch", "*/*.sym", "*/*.oas", "*/*.netlist.yaml", "*/*.intent.yaml", "*/*.sv", "*/*.v", "README.md", "LICENSE"]
```

- **`[package]`**: `name` と `version` は必須です。バージョンはパッケージの作者が付けるラベルで、インストールされるのは `rev` が
  指すコミットで、そのファイルで固定します。
- **`[dependencies]`**: 各キーは、このパッケージの回路図がその依存先のシンボルを配置するときの**ローカル名**です(`bias/ref/ref.sym`)。
  値は `git` と `rev`(どちらも必須。タグ、ブランチ、コミット)を持つテーブルで、省略可能な `subdir`、`package`(持つべき
  [package] の名前。省略時はキー)、`version` を持てます。`{ subdir = "..." }` だけのものは**兄弟**です: 同じリポジトリの同じ
  コミットにある別のパッケージで、`subdir` はリポジトリの最上位から数えます。または[インデックス](#packages-from-an-index)の
  パッケージ: バージョンの文字列(`sar_common = "^1.2"`)か、`version`、`package`、`index`(略称か URL。省くと、このパッケージの
  インデックス、git のパッケージでは既定のインデックス)を持つテーブルです。依存先もパッケージでなければなりません。通常の git
  の依存関係を指定できるのは `project.json` だけです。
- **`version`**: `^1.3`(同じメジャーバージョンで 1.3.0 以上。`0.x` では同じマイナー)、`~0.3`(同じマイナー)、`=1.3.1`、`^`
  のない `1.3`(`^1.3` と同じ)、`*`(何でも)、比較演算子(`>=1.2`、`>1.2`、`<2`、`<=1.4`)、すべての部分を満たすことを意味する
  カンマの並び(`>=1.2, <1.5`)。プレリリースのあるバージョン(`1.4.0-rc.1`)は、そのリリースのプレリリースを指定した要求にだけ
  合います。git の要求では `rev` が指すツリーの [package] のバージョンと照合し、インデックスの要求ではインデックスが一覧にする
  バージョンから選びます([トラブルシューティング](../troubleshooting.ja.md#a-package-from-an-index-is-refused))。
- **`[pdk]`**: [PDK との互換性](#pdk-compatibility)を参照してください。省略可能で、ないときはパッケージを確かめず、`lib status` が
  そう表示します。
- **`[exports]`**: 公開するセルです。それ以外は**内部**のセルです: インストールされ、パッケージ自身のセルが配置し、いつもどおり
  ネットリストされますが、シンボルの選択と `list_symbols` には出ず、セルの一覧では `internal` と印が付きます。名前を指定すれば
  配置もできます。`[exports]` がなければ、すべてのセルが公開です。公開するセルはどれも、パッケージのファイルの中に `.sym`、
  `.sch`、`.oas` のどれかを持つ必要があります。
- **`[files]`**: `include` はパッケージを構成するファイルを並べます。[include のファイル集合と lock](#the-include-file-set-and-the-lock)
  を参照してください。ないときは、ディレクトリのすべてのファイルです。
- **`[checks]`**: `pkg check` がパッケージのセルに DRC をどう実行するか。`drc = { deck = "sky130A_mr.drc", options = {
  density = false } }`(PDK の deck をファイル名で。オプションは true、false、数、文字列)と、`waive = [{ cell = "unit_cap",
  rules = ["m1.2"], reason = "abutment cell: clean once arrayed" }]`。免除はそのセル自身の DRC の実行にだけ効き、規則を
  1 つ以上と理由が要り、パッケージのファイルにあるセルを名指しします。PDK が Magic でもサインオフするところ(sky130、GF180、
  IHP)では、規則は検証器ごとに 1 度ずつ名指しします: KLayout の deck の分類(`m1.1`)と Magic の規則の id(`met1.1`。
  Magic の文の末尾の括弧の中の部分、なければ最初の 40 文字)です。`rules = ["m1.1", "met1.1"]` なら、細い met1 を両方で
  免除します。
- **`[renames]`**: 改名したバージョンごとの、古いセル名から新しいセル名への対応: `"1.2.0" = { comp = "comparator" }`。
  バージョンはパッケージ自身のもの以下で、1 つのバージョンで 2 つの古い名前が 1 つの新しい名前を取ることはできません。更新は
  これを使って、改名を改名として報告し、利用する側の古いセルへの参照を書き換えます([ライブラリを公開する](#publishing-a-library)を参照)。
- ほかのテーブルやキーは、その名前と既知のものを示して拒否します。`revision =` のような書き間違いが、黙って別の意味になるのを
  防ぐためです。

誤りのあるマニフェストは、場所(URL、コミット、subdir)、キー、すべきこと、そこに至った経路を示して拒否します:
`https://github.com/me/analog_ip.git @ 229914698b1f:lib: undine-package.toml: dependencies.bias.rev: missing: name a
tag, branch or commit, e.g. rev = "v1.2.0" (required by demo -> analog_ip (https://github.com/me/analog_ip.git v1.2.0
subdir lib))`([トラブルシューティング](../troubleshooting.ja.md#undine-packagetoml-is-refused))。マニフェストは 256 KiB 以下の
UTF-8 の通常のファイルです。シンボリックリンクは拒否します。

<a id="a-dependencys-own-dependencies"></a>
### 依存関係の依存関係

パッケージが依存関係を示すと、Undine はそれらを、さらにその依存関係も解決し、すべてをインストールします。プロジェクトが指定する
のは、自分で配置するパッケージだけです。`lib add` と `lib update` が解決するのは、指定した依存関係とそれが必要とするものだけで、
ほかの固定済みのパッケージは固定どおりのままです(その間に動いた `main` のような `rev` は追いません)。

- **1 つのパッケージに 1 つのバージョン。** ネットリストはサブサーキットを、レイアウトはセルを、セルの名前だけで呼ぶので、1 つの
  パッケージの 2 つのバージョンを 1 つのプロジェクトに入れることはできません。1 つのパッケージに 2 つの違うツリーを求める 2 つの
  要求は、両方の経路を示して拒否します: `sar_common: two versions are required, demo -> analog_ip 1.2.0 (v1.2.0 @
  229914698b1f) -> sar_common 1.3.1 (v1.3.1 @ 5b1c0e2a9d11) and demo -> sar_common 1.2.0 (v1.2.0 @ 0c4e2b7a1f30):
  align the revs (one version per package)`。ひし形(2 つのパッケージが 3 つ目の同じバージョンを必要とする)では、それを一度だけ
  インストールします。
- **要求に合わないバージョン** は、経路と `rev` のバージョンを示して拒否します。
- **ローカルのリポジトリ。** リモートの URL から来たパッケージは、マニフェストでローカルのリポジトリ(`file://`、`/path`、`~/...`)
  を指定できません。HTTP では、マニフェストが指定する URL もすべて、リクエスト自身の URL と同じく `--dep-root` と `--dep-host` で
  確かめます。
- **どのパッケージを誰が配置するか。** 別のパッケージが連れてきたパッケージは、プロジェクトの依存関係ではありません: `lib update`
  と `lib remove` はそれを拒否し、配置している依存関係を示します(`sar_common: placed by analog_ip; update or remove that
  instead`)。`lib remove analog_ip` は、もう何も必要としないパッケージも一緒に削除し、ほかの依存関係がまだ配置しているものは残して
  名前を示します。`lib update analog_ip` は、連れてきたパッケージ、動いたパッケージ、もう要らないパッケージを示します。
- **元に戻す** のは通常の依存関係と同じです: `project.json` と `undine.lock` を戻し、`lib sync` します。

<a id="local-names-and-aliases"></a>
### ローカル名と別名

**ローカル名** は、ライブラリのシンボルを配置するときの名前です: `C {bias/ref/ref.sym}` は、`bias` としてインストールされたもののセル
`ref` を配置します。ローカル名は**プロジェクト全体で共通**です: 各パッケージは、それを配置するローカル名ごとに
`.undine/deps/<ローカル名>/` としてインストールされ(同じファイルへのハードリンクなので、2 つ目の名前はディスクを使いません)、
シンボルの検索パスはディレクトリの 1 つのリストのままです。これで、Xschem 自身のネットリスタや、プロジェクトで開いた Xschem も、
パッケージの依存関係を見つけられます。

- **パッケージ自身の名前。** パッケージの回路図は自身のセルを `<名前>/<cell>/<cell>.sym` として配置するので、パッケージは [package] の
  名前でもインストールされます。`--package bias_gen` を付けて `bias` として追加すると、`bias` と `bias_gen` の両方でインストール
  されます(`installed as bias and bias_gen`)。ブラウザは `bias` の行に `→ bias_gen`、`bias_gen` の行に `= bias` と表示します。
- **1 つの名前に 1 つのパッケージ。** 1 つのローカル名を別々のパッケージに与える 2 つのライブラリは、両方を示して拒否します
  (`bias: one local name for two packages, ...: give one of them another local name in its requirer's
  [dependencies]`)。名前は大文字と小文字を区別せずに比べます(大文字小文字を区別しないファイルシステムでは `IP` と `ip` は 1 つの
  ディレクトリです)。
- **予約された名前。** `.undine/deps/` はシンボルの検索パスの先頭にあるので、ローカル名は、プロジェクトのライブラリの名前、PDK の
  ライブラリの名前、`devices`、Xschem のライブラリや `project.json` の `symbol_paths` の中のフォルダの名前にはできません。
  そのライブラリを隠してしまうからです。新しいローカル名は拒否します(`lib add ... sky130_fd_pr`: `sky130_fd_pr: the PDK library
  sky130_fd_pr has that name, and .undine/deps would shadow it: choose another local name; nothing was changed`)。
  `project.json` にすでにある名前はそのまま使え、`lib status` がほかのライブラリを隠していることを注記します。
- 新しいプロジェクトのライブラリにも、依存関係がインストールされている名前は付けられません。

<a id="cell-names-are-disjoint"></a>
### セルの名前は重ならない

ネットリストではセルの名前ごとにサブサーキットが 1 つ、レイアウトでは名前ごとにセルが 1 つなので、すべてのパッケージ、
プロジェクトのライブラリ、PDK のライブラリのセルは、互いに違う名前でなければなりません。解決は重なりを拒否し、セルと両側を
示します: `comparator: analog_ip 1.2.0 and sar_common 1.3.1`。

- 拒否するのは、片側がマニフェストのあるパッケージのときだけです。2 つの通常の git の依存関係や、通常の依存関係とプロジェクトの
  ライブラリは(これまでどおり)拒否しません。`lib status` は、通常の依存関係のセルと同じ名前のプロジェクトのセルを注記し、両方を
  配置するテストベンチはネットリストのときに両方を示して拒否されます
  ([トラブルシューティング](../troubleshooting.ja.md#two-cells-named-inv-are-netlisted-ainv-and-binv-and-they-differ))。
- プロジェクトについて数えるのは**論理セル**だけです: `.sch`、`.sym`、`.sv`、`.v` を持つセル。配置したセルのレイアウトの
  コピー(パッケージのセルを配置するとあなたのライブラリにできる、`.oas` だけのもの)は重なりではありません。提案の中の更新が
  それを新しくします([changeset](changesets.ja.md#reviewing-a-dependency-change))。
- パッケージ自身のレイアウトだけのセル(配置したセルのコピー、サブセル)が重なるのは、そのパッケージが依存していないパッケージの
  論理セルとだけです。
- 2 つのローカル名でインストールした 1 つのパッケージは 1 つのパッケージで、重なりではありません。
- `lib status` は、パッケージのセルと同じ名前のプロジェクトのセルを問題として報告します: 自分のほうの名前を変えてください。

<a id="pdk-compatibility"></a>
### PDK との互換性

パッケージの `[pdk]` は、そのセルがどの PDK 向けかを示し、すべてのパッケージを(依存関係が連れてきたものも)、プロジェクトの PDK
(`undine.lock` が固定するもの)と照合します:

- `family` はプロジェクトの PDK のファミリ(ciel のもの: `sky130`、`gf180mcu`、`ihp-sg13`)でなければならず、プロジェクトの
  バリアントは `variants` に含まれていなければなりません(sky130A と sky130B はメタルの積層が違います)。
- PDK のコミットは `commits` に含まれていなければなりません(コミット全体。PDK のコミットには順序がないので、範囲はありません)。
  `commits` も `compat` もなければ、`built_with` だけが受け入れるコミットです。3 つのどれもなければ、そのファミリとバリアントの
  どのコミットでも受け入れます。
- `compat` は互換性のタグ(`sky130/2025`)を示します。タグは PDK プロファイルが定義するもので、この Undine はまだどのタグも
  知りません。タグだけを示すパッケージは拒否し、コミットを `commits` に並べるよう示します。
- `built_with` は、レイアウトを描いて確かめた PDK です。受け入れる別のコミットで使っていると、`lib status` が注記します:
  `drawn on 8afc8346a57f, used at 0c4e2b7a1f30`(レイアウトをもう一度確かめてください)。
- PDK のないプロジェクトは、`[pdk]` を持つパッケージに合いません。バージョンのない PDK(ciel や volare が入れたのではない、
  ただのディレクトリ)は、コミットを確かめられないので、`commits` か `built_with` を示すパッケージに合いません: `pdk fetch` で
  入れてください。format 1 の id の 12 文字のコミットは、パッケージのコミット全体と前方一致で照合します。ネットワークでは何も
  調べません。

合わないパッケージは、追加、更新、固定のときに拒否します: `sar_common 1.3.1 does not fit this project's PDK:
sky130A@0c4e2b7a1f30 is not among commits 8afc8346a57f (required by demo -> analog_ip 1.2.0 (...) -> sar_common 1.3.1
(...))`。固定済みのパッケージが受け入れない PDK へプロジェクトを移すことも拒否します
([PDK](pdks.ja.md#moving-a-project-to-another-pdk-version))。`pdk verify --pin` と `lib lock --format 2` は、パッケージが何を
受け入れるかにかかわらず、入っている PDK を固定します(固定はそこにあるものの記録です)。`lib lock --format 2` は合わない
パッケージごとに `!` の行を表示します。その後は、パッケージか PDK が動くまで、`lib status` がそれぞれを問題として残し、`lib sync`
は `~` の警告を付けてインストールします。

<a id="trusting-a-dependencys-code"></a>
### 依存関係のコードを信頼する

セルをシミュレーションすると、そのネットリストが ngspice に指示することが実行されます。そして依存関係は誰かほかの人の成果物です:
`.control` ブロックは `shell` を実行でき、`.include` はサーバーのどのファイルでも読めます。そこで Undine は、ジョブを実行する直前に、
誰も見ていないコマンドを実行したりファイルを読んだりする依存関係の内容を、人がその依存関係をプロジェクトで信頼していない限り
拒否します。これは通常の git の依存関係も含め、**すべての**依存関係に当てはまります。

| ツール | 依存関係の中で拒否するもの |
|---|---|
| ngspice(シミュレーション、スイープ、仕様の確認) | `.control` ... `.endc` ブロック(ngspice と同じく `.control` で始まるカードすべて)、`*#` の行、そして PDK の外の絶対パス、`..` を含むパス、`$` や `~` が残るパスを持つ `.include`、`.lib`、XSPICE の `file=` |
| LVS(KLayout、Magic + Netgen) | 同じパス(そこでは制御コードは実行されません) |
| Verilator(RTL のシミュレーション) | どこに現れても `$c` と `$system`(マクロの引数としても)、`` `systemc_* ``、DPI の import、絶対パスや `..` や `~` を含む `` `include `` / `$fopen` / `$dumpfile` / `$readmem*` / `$writemem*` のパス、それらのコードを組み立てる `` `define `` の本体 |
| LibreLane(トップのライブラリが依存関係であるフロー、または RTL が依存関係のモジュールを取り込むフロー) | Verilator のシミュレーションが拒否するもの。実行に何かをコピーする前に確かめます |
| Verilator の lint | `` `include `` のパスだけ |
| Xschem のネットリスタ(netlist ビューの Xschem バックエンド) | 依存関係の `.sch` や `.sym` の属性にある `tcleval(...)`(`tcl\eval(` のようにバックスラッシュを交えて書いたものも)(と `[` や `$` を含む `expr(`) |

ある行が依存関係のものとみなされるのは、それが依存関係のセルから来たとき、またはそのシンボルの 1 つから作られたとき(あなたの
回路図に配置したシンボルの `format` や `template`)です。RTL では、トップのセルが依存関係のものなら依存関係の RTL ファイルを
すべて確かめ、依存関係のモジュールを使う自分のトップでは、取り込む依存関係のファイルを確かめます
([依存関係のモジュール](rtl.ja.md#modules-of-a-dependency))。`..` のない相対パスは通り、PDK のディレクトリの下の絶対パスも通ります:
PDK のモデルファイルは PDK として信頼されます。Undine 自身のバックエンドでの netlist ビューは警告するだけです(`not trusted: would
be refused in a simulation: ...`)。拒否は、見つかったものすべて、セル、依存関係、すべきことを示します:

```
ip/opamp (dependency analog_ip 1.2.0, not trusted): code block s1 line 1: .control; a person can trust analog_ip@1.2.0 in this project (undine lib trust demo ip, or Trust... in Undine); an agent cannot
```

**信頼する** のは人の判断で、1 つのプロジェクトで 1 つのバージョンに対して行います:

- コマンドラインから: `lib trust PROJECT NAME` は見つかったものを表示して尋ねます(`trust analog_ip@1.2.0 in demo? [y/N]`)。
  `--yes` を付けると尋ねません。端末がなく `--yes` もなければ拒否します。`lib trust PROJECT NAME --untrust` で信頼を取り消します。
- ブラウザで: 拒否の中の **信頼...**(シミュレーション、LVS、RTL のパネル)か、ライブラリブラウザの依存関係の行の盾のボタンで、
  見つかったものをファイルと行ごとに並べたダイアログが開きます。**信頼する** は、表示しているバージョンちょうどを信頼します
  (その間に sync や update があると、もう一度尋ねます)。
- エージェントにはできません: MCP のツール、`undine call` のコマンド、クライアントのメソッドのどれも信頼できず、エージェントは
  あなたに尋ねるよう指示されています([設計エージェントと MCP](assistant.ja.md))。

信頼は、バージョンごとのキーとして `project.json` に残ります: `"trusted": ["analog_ip@1.2.0", "ip@229914698b1f"]`。パッケージの
名前とバージョン、マニフェストのない依存関係ではそのローカル名とコミットです。`lib update`、`lib remove`、`lib lock` は、依存関係を
変えたり外したりするとそのキーを取り除くので、新しいバージョンはもう一度信頼されるまで拒否されます。`lib sync` は取り除くものの
キーを取り除き、ロックになかった内容のパッケージを加えると、以前から残っているその名前のキーを取り除きます(名前とバージョンは
どのリポジトリでも名乗れるからです)。changeset の作業コピーはプロジェクトの今の信頼だけを使うので、人が与えた信頼も取り消した
信頼も、エージェントの開いている changeset に届きます。信頼はプロジェクトで与えるもので、changeset のプレビューでは与えられません
(そこでの拒否は **信頼...** の代わりにそのことを示します)。

`lib status` は、そのような内容を持ち信頼されていない、インストール済みの依存関係をそれぞれ注記し、その行に `trusted` か
`not trusted` を表示します。`lib add` と `lib update` は、それぞれについて `~` の行を表示します。

!!! warning "信頼が及ばないもの"

    この規則は、Undine がジョブを実行するときに当てはめます。Undine の外でプロジェクトを開いた Xschem や、シェルを持つプロセスが
    `project.json` を書き換えることは確かめません。信頼はパッケージの名前とバージョンに結び付き、コミットには結び付きません: 手で
    同じバージョンの別のコミットに書き換えた `undine.lock` を sync しても、信頼は残ります。`undine.lock` の変更は、コードと同じように
    レビューしてください。

<a id="the-include-file-set-and-the-lock"></a>
### include のファイル集合と lock

`[files] include` は、パッケージを構成するものを並べます。format 2 の lock では、`lib add`、`lib update`、`lib lock` はそのファイル
(とマニフェスト)だけをインストールし、エントリに `"files": "include"` と記録します。その `tree` は含めたファイルだけのハッシュで、
どのマシンでも同じです。`include` の外のファイル(テスト、CI のスクリプト、大きな特性評価の結果)は、ストアに取得もインストールも
しません。

- パターンは、パッケージのディレクトリの下のパス全体に `/` 区切りで合わせます: `*`、`?`、`[...]` は 1 つの部分の中だけに合うので、
  `*/*.sch` はセルのフォルダの回路図に、`*.sch` は最上位のファイルだけ(どのセルのものでもない)に合います。`**` はスラッシュの間に
  単独で書き、いくつの部分にも合います(`docs/**`)。先頭の `/`、
  `..`、空の部分は使えません(ディレクトリは `dir/**` と書きます)。
- 選んだファイルには、セル(`.sch`、`.sym`、`.oas`、`.sv`、`.v` のビューを持つセルのフォルダ)が少なくとも 1 つと、公開するセルが
  すべて含まれていなければなりません。ライブラリの直下のセルのファイル(セルのフォルダより前の配置)を選ぶと、メッセージとともに
  拒否されます: パッケージのプロジェクトを一度開いて(セルがフォルダへ移ります)、新しいバージョンを公開してください。
- 以前に固定した依存関係(`files` のキーのないエントリ)は、`lib update` か `lib lock` が書き直すまで、ディレクトリのすべての
  ファイルを持ちます。`lib sync` はエントリを変えません。format 1 の lock では、すべてのファイルをインストールします。

format 2 の lock は、直接の依存関係を `libraries` に、マニフェストを通してだけ届くパッケージを `packages` に、そのバージョン、
ローカル名、依存関係とともに保ちます([undine.lock](../reference/data.ja.md#undinelock))。

<a id="licences-and-vendoring"></a>
### ライセンスと vendor

依存関係のファイルは、公開した人のリポジトリに残ります。リポジトリが消されたり、private にされたり、書き換えられたりすると、
まだストアに持っていないすべてのマシンで、そのバージョンが失われます。そこで、テープアウトに使ったものは自分の写しを持ちます:

```sh
pixi run python -m undine pkg licenses demo          # 固定した各依存関係と PDK のライセンス
pixi run python -m undine pkg vendor demo out/       # out/vendor/: 固定した木、vendor.json、LICENSES.*
```

`pkg vendor` は固定したすべての木を、1 つずつディレクトリに分けて普通のファイルとして書きます。パッケージは
`<package>@<version>/`、素の git 依存は `<name>@<commit>/` です。`vendor.json` には、それぞれについて lock が記録するもの
(インデックス、git の URL、subdir、commit、木のハッシュ)と、PDK の固定を記録します。`LICENSES.json` と `LICENSES.md` は
ライセンスの一覧です。パッケージのライセンスはマニフェストから、なければインデックスから取ります。素の git 依存には記録が
ないので、代わりに最上位の `LICENSE`、`COPYING`、`NOTICE` のファイルを示します。PDK は記録しますがコピーしません。ciel の
リリースが保っており、`pdk fetch` でもう一度インストールできます。

どの木も、`vendor/` を置く前にハッシュし直して lock と比べます。木はストアから、またはそれが固定した木そのものであれば
プロジェクトのインストールから取ります。どちらにもない木は、尋ねてから取得します(`--yes` なら尋ねずに取得し、`--offline`
なら拒否します)。

[テープアウトのエクスポート](tapeout.ja.md)は、すべてのバンドルに同じ手順を実行し、その `report.json` が vendor した木と
ライセンスを一覧にします。

その写しから、リポジトリもネットワークもなしにプロジェクトをインストールし直すには:

```sh
pixi run python -m undine pkg sync demo --from-vendor tapeout/tt-sky130-analog/tt_um_demo-20261121-101500
```

vendor したディレクトリは、どのファイルもストアに入れる前に、それぞれハッシュして `undine.lock` と比べます。手で変えた、
加えた、消したファイルがあれば拒否し、何も読み込みません。そのあと lock をオフラインでインストールします。

<a id="publishing-a-library"></a>
### ライブラリを公開する

プロジェクトのライブラリは、マニフェストを持ち、リリースのタグを付けた git のリポジトリにあり、`pkg check` に通れば、
ほかの人が追加できるパッケージになります。公開はコマンドラインで行います([設計](../design/packages.ja.md#phase-5-status)の段階 5):

```sh
pixi run python -m undine pkg init demo/analog_ip --license Apache-2.0    # undine-package.toml を書く
(cd ~/undine-projects/demo && git add libs/analog_ip && git commit -m "analog_ip 0.1.0" && git tag v0.1.0)
(cd ~/undine-projects/demo && git push origin HEAD v0.1.0)      # 利用する側が取得するリポジトリにタグを置く
pixi run python -m undine pkg check demo/analog_ip            # 検証と実行(PDK のインストールが要る)
pixi run python -m undine pkg pack demo/analog_ip             # インデックスの行を表示する(報告へのリンクは含まない)
pixi run python -m undine pkg publish demo/analog_ip --dry-run  # すべての確認と、実行するものの表示
pixi run python -m undine pkg publish demo/analog_ip            # 書き込みのたびに尋ねる
```

ライブラリは `PROJECT/LIBRARY`(`--root` の下)か、そのディレクトリで指定します。

- **`pkg init`** は、ライブラリとそのプロジェクトからマニフェストの下書きを作ります。シンボルのあるセルが `[exports]` に、
  プロジェクトの PDK が `[pdk]` に(`built_with` はそのコミット)、回路図が置くインデックスの依存関係が `[dependencies]` に
  なり、`repository` は git の remote `origin` です。推測した値をそれぞれ表示するので、読んで確かめ、足りないと言われたものを
  加えてください(公開にはライセンスが要ります)。
- **タグ**は `v<version>`、リポジトリに複数のパッケージがあれば `<name>-v<version>` です。`pkg pack` と `pkg check` は、
  パッケージのディレクトリにコミットしていない変更も追跡していないファイルもなく(リポジトリのほかの部分は見ません)、HEAD が
  そのタグにあることを求めます。`pkg check` は、`repository` の URL がそのコミットでタグを渡すかどうかも尋ねるので、先に
  タグを push してください(`--offline` ならこれを省き、警告を出します)。
- **`pkg check`** は `<project>/.undine/check/<name>-<version>/undine-check.json` を書きます。まず PDK の要らないもの:
  実行したコミットと木、ファイルのサイズ(50 MB を超えるものも Git LFS のポインタもないこと)、ライセンス(SPDX の式)、
  依存関係(インデックスのものだけで、解決できること)、PDK(`built_with` がプロジェクトの PDK であること)、回路図が置く
  ライブラリ(パッケージ自身、宣言した依存関係、PDK のライブラリ)、公開するセルの意図にあって公開するファイルにないスペック
  (その `.intent.yaml` が `[files].include` の外にある)、そしてすべてのコードブロックと RTL ファイルで、利用する側の
  プロジェクトで[信頼の規則](#trusting-a-dependencys-code)が拒否するものには印を付けます。次に実行です。タグの木の上で
  (作業コピーの上ではなく)、報告の隣の専用のプロジェクト `.undine/check/<name>-<version>/work/` で、プロジェクトの PDK と、
  その `undine.lock` が固定する依存関係のバージョンを使って実行します:
    - 公開する各セルの**シンボルの検証**(ピンと回路図のポートの比較)と**ネットリスト**;
    - レイアウトのあるすべてのセルの **DRC**。`[checks]` の deck(既定は PDK の最初の KLayout の deck)とオプションで実行し、
      PDK が Magic でもサインオフするところでは Magic の `drc(full)` も実行します。免除を除いて両方がきれいなら、セルは
      きれいです;
    - レイアウトと回路図のあるすべてのセルの **LVS**(KLayout)。ERC の指摘は警告です;
    - 公開する各セルの意図の**スペック**。各スペックが示すコーナーと温度で測ります。

  Undine が生成した PCell の変種と、レイアウトだけを持ち、パッケージの別のレイアウトのセルが置くセル(固めたマクロが置く
  標準セル。パッケージは `.oas` 1 つに 1 セルで持つ)は、単独ではなく、それを置くセルの中で検証します(単独では、標準セルは
  行のタップのセルが満たすラッチアップやウェルの規則で失敗する)。`[exports]` が名指ししなければ公開もしません。名指しすれば
  単独で検証し、どのセルも置かないレイアウトのセルも同じです。`--no-run` でも報告はそれを示します。ジョブは `work/runs/` に残り(報告は id で
  示します)、2 回目の `pkg check` は入力が同じ実行を再利用し、`--fresh` ならすべてを実行し直します。同時に動く DRC / LVS の
  ジョブは `--jobs N` 個まで(既定は `UNDINE_PKG_CHECK_JOBS`、なければコア数の半分で 4 まで)、シミュレーションはいつもどおり
  待ち行列に並びます(`UNDINE_SIM_JOBS`)。`--timeout SECONDS`(既定は `UNDINE_PKG_CHECK_TIMEOUT`、6 時間)を過ぎると、
  まだ動いているものを止め、報告は incomplete になります。Ctrl-C は実行を止め、報告を書きません(終了コード 130)。
  `undine serve` が動いていてもいなくても動き、1 つのバージョンの検証は一度に 1 つです。
- **報告を通らなくするもの**は、どの問題もです。たとえば: 実行しなかった、または失敗した検証、回路図と合わないシンボル、
  シンボルのない公開する回路図(テストベンチ、つまりポートのない回路図には要りません)、どちらかの検証器で免除されていない
  DRC の違反、LVS の不一致、いずれかの点で満たさない、またはすべての点で測れていないスペック、ファイルが lock と違う PDK、
  実行のためにインストールできない依存関係。**警告**は報告を通らなくしません: 何にも当たらなかった免除(消してください)、
  それを置くセルの中で検証するセルの免除(何もしません。消してください)、
  ERC の指摘、ネットリストの警告、意図と違う辺にあるシンボルのピン、代わりのモデルで測ったスペック、回路図のない公開する
  シンボルやレイアウトだけのセル、インデックスの受け入れる最新より古いバージョンで検証した依存関係。コマンドはセルごとに
  1 行を表示し(`symbol ok  netlist ok  drc ok (klayout 0, magic 0; 1 waived)  lvs match  specs 2/2 met`)、報告が通れば
  0 で終わります。
- **`pkg check --no-run`** は最初の部分だけを作ります。PDK のない機械のためで、その報告は決して通りません。
- **semver の報告**(PDK が要らないので `--no-run` でも作る)は、公開するセルを前のバージョンと比べます。前のバージョンは、
  インデックスにある、取り下げられてもプレリリースでもない、いちばん新しい下のバージョンで、なければリポジトリのいちばん
  新しい下のリリースタグ(プレリリースでないもの)です。公開するセルの削除や公開の取りやめ、公開するセルのシンボル、
  回路図、レイアウトの削除、シンボルのピンの削除、改名、移動、追加、シンボルの引数の削除、レイアウトの外形やレイアウトの
  ピンの図形やメタルの変更、`[pdk]` のバリアントの削除は破壊的で、メジャーバージョンが要ります(1.0 から。0.y ではマイナー、0.0.z
  ではパッチの部分)。新しく公開するセル、レイアウトのピン、ビューと、`[renames]` による改名にはマイナーバージョン(1.0 より
  前はパッチ)が、ほかの編集にはパッチが要ります。上げ方の足りないバージョンは検証に通らず、問題が使うべきバージョン
  (`semver.next`)を示します: `1.0.1 after 1.0.0 (index) raises the patch part, but the changes need a major version
  (2.0.0): inv: symbol pin y removed: ...`。セルのフォルダより前に公開した前のバージョン(セルのファイルがライブラリの直下にある)は、
  セルごとには比べません: 報告には破壊的な変更 `layout_format` が 1 つだけ出るので、セルのフォルダで公開する最初のバージョンには
  メジャーバージョン(1.0 より前はマイナー)が要り、それ以降のバージョンを比べる基準になります。セルを改名するときは新しいバージョンの manifest にそう書くと、利用する側の更新に
  改名として出ます:

  ```toml
  [renames]
  "1.1.0" = { comp = "comparator" }
  ```

  `--previous VERSION` で別のバージョンと比べます(`--previous none` は最初のリリース)。実行したときは、それ以来結果の
  変わったスペックを、プロジェクトにある前のバージョンの報告(`.undine/check/<name>-<previous>/`)か、
  `--previous-report FILE` で渡した報告から一覧にします。
- **セルの名前を変える。** ファイルの名前を変え、上のように新しいバージョンの下に `[renames]` でその改名を書きます(マイナー
  バージョン、1.0 より前はパッチ)。利用する側の更新は、削除と追加ではなく `comp -> comparator` と報告し、回路図の参照を書き換えられます。
  できるだけピンは元のままにします。新しいシンボルのピンが違うインスタンスは、一つずつ利用する側に伝えられます。チェックの
  報告のスペックの結果は、利用する側が更新するときに、あなたが `built_with` の PDK で走らせた結果として示されます。
- **`pkg pack`** は、`pkg publish` がインデックスに加える行を、利用する側が計算するのと同じ木のハッシュとともに表示します。
  ただし `--check FILE` と `--check-url URL` の両方を与えないかぎり、報告への `check` のリンクは含みません。そのリンク
  (`check: {url, sha256}`)は `pkg publish` が加えます。
- **`pkg publish`** はその行をインデックス(`--index`、既定は `undine`)にプルリクエストとして加えます。パッケージの
  リポジトリには何も push しません。まずすべてを確かめ、それから書き込みます:
    - `repository` の URL が HEAD でタグを渡すこと(先にタグを push する)と、そこから読み直した木。
    - (取得し直した)インデックスが、yank されていてもいなくても、そのバージョンをまだ載せていないこと(バージョンは決して
      置き換えない)。名前が予約されておらず(`devices`、PDK のファミリーやライブラリ)、`_` を除くと載っている名前に等しくて
      それが別のリポジトリから来ている、ということもないこと(前と別のリポジトリから来る新しいバージョンは警告)。
    - この木について通った検証の報告: `<project>/.undine/check/<name>-<version>/undine-check.json` で、ないか別の commit の
      ものなら `pkg check` が作り直します(`--check FILE` は別のものを示し、作り直しません)。通らない報告は拒否するので、
      `pkg check` の示すものを直してください。
    - 報告を置く場所: GitHub ではタグの release の asset `undine-check.json` になり(`gh release upload`。タグにまだ
      release がなければ `gh release create`。下書きの release は拒否する)、publish は asset の URL をログインなしで読み
      直します。GitHub が新しい asset を渡すのはアップロードの数秒後なので、1 分まで読み直します。それでも何もなければ
      (非公開のリポジトリ)拒否します。リポジトリを公開すれば、もう一度の publish が渡されている asset を見つけます。
      それ以外では、https で渡される場所にファイルを置き、`--check-url URL` を与えます。publish はそれを読み、バイトが
      違えば拒否します。インデックスの行はその URL と SHA-256 で報告をリンクし、インデックスの CI がそれを確かめます。
    - git があなたの名前とメールアドレスを知っていること(`git config --global user.name ...`)。インデックスの commit は
      あなたのものです。

  行はインデックスのブランチ `undine/publish/<name>-<version>` に置きます。`gh` が入っていてログインしていれば
  (`gh auth login`)、インデックスに push できるとき(その持ち主)はそこに push し、そうでなければあなたの fork
  `<you>/<index>` に push します(なければ `gh repo fork` で作る)。そして `gh pr create` がプルリクエストを開きます。本文は
  報告の要約(セル、DRC、LVS、スペック、免除とその理由、semver、印の付いたコード)とリンクと SHA-256 で、レビューする人が
  それを読みます。gh がないか、インデックスが GitHub にないときは、ブランチをインデックスの URL(か `--push-url URL`)に
  push し、プルリクエストを開く場所を表示します。git はパスワードを尋ねません。ssh の URL を使うか、https で git に gh の
  ログインを使わせてください(`gh auth setup-git`)。

  書き込み(release の作成かそこへのアップロード、fork、push、プルリクエスト)はそれぞれ、そのとおりのコマンドを表示して
  `[y/N]` で尋ねます。端末がなければ、`--yes` を与えないかぎり拒否します。ほかの何も、環境変数もアシスタントも、yes とは
  言えません。`--dry-run` はすべてを確かめ、コマンドとプルリクエストの本文を表示し、どれも実行しません。no と答えるとそこで
  止まり、その前に何を実行したかを示します。もう一度 publish を実行してください。済んだもの(このバイトを渡す asset、
  この行のブランチ、あなたの開いたプルリクエスト)は二度は行いません。その名前で別の行のブランチや、ほかのファイルも変える
  ブランチは拒否します。先にそのプルリクエストをマージするか閉じ、ブランチを消してください。プルリクエストがすでにマージされた
  ブランチは置き換えます(どの push とも同じく尋ねる)。別のバイトの release の asset `undine-check.json`(前の報告のものなど)
  は、インデックスの行がリンクしているかもしれないので、決して置き換えません。それが渡す報告で publish する(`--check
  FILE`)か、何もリンクしていなければ asset を消してください。報告の要らない確認は `pkg check` の実行の前に行うので、そうした
  拒否で DRC や LVS を実行することはありません。新しいインデックスには、何かを公開する前に
  最初の commit、`{"name": ..., "format": 1}` の `config.json` が要ります。
- **`pkg yank NAME@VERSION [--reason TEXT]`** は、載っているバージョンに同じやり方で yank の印を付けます。パッケージの
  ファイルがその行の `yanked` だけ違うブランチ `undine/yank/<name>-<version>` と、理由を書いたプルリクエストです。解決は
  そのバージョンを飛ばし、それを固定しているプロジェクトはそのまま使え、`pkg status` が警告します。`--undo` は yank を
  取り消します(`undine/unyank/...`)。yank は誰でも頼めます。決めるのはインデックスのレビューをする人です。

<a id="the-indexs-ci"></a>
#### インデックスの CI

インデックスは、受け取るプルリクエストを GitHub Actions の `pkg index check` で自分で確かめます。PDK の要らないことを
繰り返します(DRC と LVS はあなたの `pkg check` のものです):

- プルリクエストが変えるのはパッケージのファイルだけ。`config.json` や `.github/` の下の変更、パッケージの置き場所でない
  `.jsonl` ファイル(`an/al/analog_ip.jsonl` のはず)、消したファイルや消したバージョンは拒否します。ほかのファイル
  (README)はレビューする人への警告です。
- 既存の行が変わるのは `yanked` の値だけで、`pkg yank` の書くとおりのバイトであること。既存の行のあとは新しい行で、
  それぞれ `pkg publish` の書くとおり(CR なし、空行なし、同じキーを二度書かない)であること。
- 新しい行はそれぞれ: yank されていない。名前が予約されておらず、別のリポジトリの名前に近すぎない。そのパッケージの前の
  バージョンと同じリポジトリから(別のリポジトリへの移動は拒否し、インデックスの持ち主が手でマージする)。利用者が取得できる
  URL(https、ユーザーやパスワードなし)。`check.url` から取った報告が行の SHA-256 で、その名前、バージョン、commit、木、
  subdir のもので、通っていること。(報告の)タグがその commit を渡すこと。その commit で読んだ木が行のハッシュとサイズで
  あること。そこのマニフェストが `pkg pack` の書くのと同じ行になること(ライセンス、exports、`[pdk]`、依存、
  `repository`)。このインデックスへの依存がその行から解決できること。木のコードブロックと RTL ファイルが報告に載っている
  こと(信頼の規則が拒否するものは警告として示す)。

ですから行が通るのは、通った報告、つまり実行込みの `pkg check` があるときだけです。まず自分のクローンで確かめてください:

```sh
git -C ~/undine-index fetch origin
pixi run python -m undine pkg index check ~/undine-index --base origin/main --url https://github.com/acme/undine-index.git
pixi run python -m undine pkg index check ~/undine-index --all     # すべての行(yank した行の問題は警告)
```

`--base REV` は HEAD が REV とのマージベースから変えたものを、`--all` はすべての行を確かめます。`--url` はインデックスの
公開の URL(省略時はクローンの `origin`)。`--json` は結果をデータで表示し、`--summary FILE` は Markdown の要約を追記します。
通れば終了コード 0、そうでなければ 1 です。インデックスにこの CI を付けるには、持ち主がワークフローのファイルを加え、
その `check` ジョブを既定のブランチの必須のステータスチェックにします:

```sh
pixi run python -m undine pkg index workflow --undine-ref <undine-eda の commit> > .github/workflows/undine-index.yml
```

これはプルリクエストごとに(`pull_request_target` ではなく、読み取りだけの権限で、シークレットなしで)、また頼めば
すべての行について実行します。ワークフローを書き換えるプルリクエストは、書き換えた自分の写しで実行されます。そのため
確認は `.github/` の下の変更をすべて拒否し、持ち主は `.github/` を自分だけのものにしておきます(`CODEOWNERS` の記載と
ブランチの保護)。ジョブは Undine を GitHub から `UNDINE_REF` でインストールし、Rust のコアをビルドするので数分かかります。

ブラウザに公開のボタンはなく、アシスタントのツールもありません。公開は、あなた自身がコマンドを実行することです。

## undine.lock

ロックファイルには、依存関係のほかに、設計が依存しているものも記録します: PDK のバージョン(`project.json` が固定する id。
[プロジェクトが PDK を固定するしくみ](pdks.ja.md#how-a-project-pins-its-pdk)を参照)と、KLayout、Xschem(回路図が使う `devices/` のシンボルを含む)、
ngspice、Magic、Netgen のバージョンです。新しいプロジェクトは、ロックされた状態で始まります。
ツールのバージョンは、Undine が最初に見つけた実行ファイルのものです。`$UNDINE_TOOLS` が設定されているとき(`pixi run` が設定します)は、
`$UNDINE_TOOLS/bin`、次に Undine が動いている Python 環境の bin ディレクトリ、次に `PATH` の順に探し、`~/undine-tools` は探しません。
`$UNDINE_TOOLS` が設定されていないときは、Undine が動いている Python 環境(pixi、conda、仮想環境。システムの Python は除く)、
次に `~/undine-tools/bin`、次に `PATH` の順に探します。

lock には 2 つの形式があります。lock がすでに format 2 でなければ、どのコマンドも **format 1** で書きます。依存関係はコミットと、
`git archive` が出したファイルに対する `sha` で、PDK は id で、ツールはバナーで固定します。

```json
{
  "format": 1,
  "pdk": "sky130A@8afc8346a57f",
  "tools": {"klayout": "KLayout 0.30.12", "xschem": "XSCHEM V3.4.5", "ngspice": "ngspice-47 : ...", "magic": "8.3.678", "netgen": "Netgen 1.5.272"},
  "libraries": {
    "analog_ip": {"git": "https://github.com/me/analog_ip.git", "rev": "v1.2.0", "subdir": "lib",
                  "commit": "229914698b1fb16a629bb73109b39eb1aba40eae", "sha": "e6d28176…"}
  }
}
```

**format 2** はより多くを固定し、書くのはそれを必要とするコマンドだけです: `pdk verify PROJECT --pin`、`lib lock PROJECT
--format 2`、そして `pkg add` と `pkg migrate`。インデックスのパッケージには format 2 が必要なので、この 2 つは format 1 の lock を
`lib lock --format 2` と同じように変換します(古い Undine は format 2 の lock を書き換えずに拒否するので、先にプロジェクトの全員がこのバージョンを使っていることを確かめて
ください):

```json
{
  "format": 2,
  "pdk": {"id": "sky130A@8afc8346a57f", "family": "sky130", "variant": "sky130A",
          "commit": "8afc8346a57fe1ab7934ba5a6056ea8b43078e71",
          "source": "ciel static-web:https://fossi-foundation.github.io/ciel-releases",
          "libraries": ["sky130_fd_pr", "sky130_fd_sc_hd"],
          "tree": {"libs.tech": "sha256:41c0…", "libs.ref/sky130_fd_pr": "sha256:9a7e…", "libs.ref/sky130_fd_sc_hd": "sha256:0f3b…"}},
  "tools": {"undine": "0.1.0 (3f9c2e1)", "pixi_lock": "sha256:13be…",
            "klayout": {"version": "0.30.12", "from": "pixi"}, "xschem": {"version": "3.4.5", "from": "pixi"},
            "ngspice": {"version": "47", "from": "pixi"}, "magic": {"version": "8.3.678", "from": "pixi"},
            "netgen": {"version": "1.5.272", "from": "pixi"}},
  "libraries": {
    "analog_ip": {"git": "https://github.com/me/analog_ip.git", "rev": "v1.2.0", "subdir": "lib",
                  "commit": "229914698b1fb16a629bb73109b39eb1aba40eae", "tree": "sha256:e6d28176…"}
  }
}
```

- **依存関係。** format 2 の lock では、`lib add`、`lib update`、`lib lock` は依存関係を `tree` で固定します。git のオブジェクトから
  直接読んだファイルのハッシュで、`.gitattributes` や `core.autocrlf` がどうであれ、どのマシンでも同じになります
  ([正確な規則](../design/packages.ja.md#index))。すでに固定したエントリは、それらのコマンドが書き直すまで `sha` のままです。
  `lib sync` はエントリを書き換えません。
- **パッケージ。** それらのコマンドが解決した[パッケージ](#packages)のエントリは、`package`、`version`、ローカル名の `names`、
  `deps`(`{ローカル名: パッケージ}`)、`files: "include"` も記録します。ほかのパッケージだけが依存するパッケージは、パッケージ名を
  キーにした別の表 `packages` に入ります([データ配置](../reference/data.ja.md#undinelock))。`lib sync` は各エントリを、その
  すべての名前でインストールします。
- **PDK。** commit 全体、どこから来たか、ライブラリ、部分ごとのハッシュ。これで、入れた後に変わった PDK に気づけます
  ([PDK をファイルで固定する](pdks.ja.md#pinning-the-pdk-by-its-files))。
- **ツール。** Undine 自身のバージョンと commit、その `pixi.lock` のハッシュ(Undine が pixi の環境の外で動いていれば null)、
  ツールごとのバージョン番号と実行ファイルの出どころ(`pixi`、`UNDINE_TOOLS`、`~/undine-tools/bin` なら `undine-tools`、ほかの conda や
  仮想環境なら `env`、`PATH`)。

`lib status`(とウィンドウ上部の **バージョン固定済み** / **固定バージョンとの不一致 N 件** のバッジ)は、ここと食い違うものをすべて
表示します。行は 3 種類です:

- **問題**(`!`。バッジに件数が出て、`lib status` は終了コード 1): project.json が指定するとおりにロックされていない依存関係
  (`unlocked`)、ない依存関係、別のコミットや変更された依存関係、project.json がもう指定しないのに、まだインストールかロックされて
  いる依存関係(`leftover`。`lib sync` が削除します)、PDK がない、または lock の固定と違う、undine.lock がない、プロジェクト外の
  ディレクトリからリンクしたライブラリ、追加の `symbol_paths`(後の 2 つはプロジェクトと一緒にバージョン管理されません)。
  パッケージについてはさらに: 固定した PDK(または project.json が求める PDK)に合わないパッケージ、パッケージのセルと同じ名前の
  プロジェクトのセル、パッケージが必要とするものをインストールしない lock(依存するパッケージが lock にない、1 つのローカル名が
  2 度使われている: `lib lock` で解決します)、`name@version` のキーでない project.json の `trusted` の項目。
- **警告**(`~`): バージョンや出どころの違うツール。ここで見つかった実行ファイルの場所も表示します。例:
  `klayout: locked 0.28.17, here 0.30.12 from PATH (/usr/bin/klayout)`。これは更新ではなく、別の場所にある同じツールが先に見つかった
  だけのことがよくあります(CLI とサーバーが別の環境から起動された場合、`$UNDINE_TOOLS` があるかないかが違う場合など)。ツールは
  pixi が固定していて、パッチリリースの違いで誰かを止めるべきではないので、ツールで lock が通らなくなることはありません。ほかに、
  Undine のバージョンの違いと、`pixi_lock` が null の format 2 の lock(ツールが固定されていなかった)も警告です。
- **注記**: PDK が未検証、未確認、未固定であること([PDK の状態](pdks.ja.md#pdk-states))、同じバージョンの Undine の別の commit や
  別の `pixi.lock`、format 1 では出どころを記録していないこと。依存関係については: シミュレーションが拒否する内容を持ち
  [信頼](#trusting-a-dependencys-code)されていない依存関係、`[pdk]` のないパッケージ(または通常の依存関係: PDK との互換性を
  確かめていない)、`built_with` と別のコミットで使っているパッケージ、通常の依存関係のセルと同じ名前のプロジェクトのセル、
  `project.json` にすでにあって Xschem のライブラリや `symbol_paths` のフォルダを隠している依存関係の名前。

依存関係の行には、パッケージとバージョン、プロジェクトが信頼しているかどうかを表示します(別のローカル名のパッケージは
`-> bias_gen 0.3.2`)。別のパッケージが連れてきたパッケージは、次の行にその経路を表示します:

```
  PDK                  pdk        unverified     sky130A@8afc8346a57f
  analog_ip            dependency ok             https://github.com/me/analog_ip.git v1.2.0 @ 229914698b1f  analog_ip 1.2.0, trusted
  sar_common           dependency ok             https://github.com/me/sar_common.git v1.3.1 @ 5b1c0e2a9d11  sar_common 1.3.1, not trusted
                       via demo -> analog_ip 1.2.0 (v1.2.0 @ 229914698b1f) -> sar_common 1.3.1 (v1.3.1 @ 5b1c0e2a9d11)
~ klayout: locked 0.30.12 from pixi, here 0.30.12 from PATH (/usr/bin/klayout)
  note: PDK sky130A@8afc8346a57f: unverified (trust on first use): it matches the hashes pinned in undine.lock, which no PDK profile publishes yet
  note: library sar_common: 1 cell with .control (not trusted): a simulation using it needs `python -m undine lib trust demo sar_common`
as locked
```

ロックはバージョンだけを記録し、マシンごとに違うパスは記録しません。ツールを意図して更新した後は、`lib lock` で使用中のバージョンを
記録します。format 2 の lock では、ツールだけを記録し、PDK の固定には触れません。`project.json` の依存関係を変えた `git pull` の後も
`lib lock` を実行し、それから `lib sync` します([sync は lock をそのままインストールする](#sync-installs-the-lock-as-it-is))。
プロジェクトを別の PDK バージョンへ移すときは、`lib lock` ではなく `set-pdk` を使います。`set-pdk` は `project.json` も書き換え、
古いバージョンを `pdk_history` に残します([プロジェクトを別の PDK バージョンへ移す](pdks.ja.md#moving-a-project-to-another-pdk-version))。
lock を作ったコマンドはそう表示します: `created undine.lock (format 1)`。

lock を読むコマンド(`lib`、`pdk`、`set-pdk`、ロックのダイアログ)はどれも、より新しい Undine が作った、より新しい形式(3 以上)の
lock を拒否し、何も変えません: Undine を更新してください(`git pull` の後に `./setup.sh`)。正しい JSON でない lock や、どの Undine も
書かない `format` を持つ lock も同じように拒否します: 直すか、`git checkout undine.lock` で元に戻してください
([トラブルシューティング](../troubleshooting.ja.md#undinelock-has-format-3-made-by-a-newer-undine))。

`undine.lock` はバージョン管理に入れてください。`.undine/`(インストールした依存関係)は
[`git-setup`](../reference/data.ja.md#version-control-with-git) が除外します。
