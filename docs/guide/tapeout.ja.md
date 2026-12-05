# テープアウト

レイアウトエディタのロケットのタブに、シャトルが求めるものがまとまっています。対象を選び、レイアウトをチェックし、サインオフ一式を実行して、
バンドルを出力します。完成したセルからバンドルまでを順にたどるには、チュートリアルの
[Tiny Tapeout でテープアウト](../tutorials/tiny-tapeout.md)を参照してください。対象は次の 4 つです:

- **Tiny Tapeout - SKY130 analog**
- **wafer.space - GF180MCU die**
- **ChipFoundry - Caravel user project (SKY130)**
- **Layout hygiene only (any shuttle)**

どのバンドルにも `vendor/` が入ります。プロジェクトが固定した依存関係を普通のファイルとして収めたもの、`undine.lock` が固定する
ものを記録した `vendor.json`(PDK も含みます。PDK は記録するだけでコピーしません)、`LICENSES.md` / `LICENSES.json` です。これで
バンドルは、依存関係のリポジトリが残り続けることに頼らずにすみ、`pkg sync --from-vendor BUNDLE` でそこからプロジェクトを
インストールし直せます([ライセンスと vendor](libraries.ja.md#licences-and-vendoring))。`report.json` は vendor した木とその
ライセンスを一覧にします。固定した木がストアにもインストールにもないときは、`vendor/` なしでバンドルを書き、`report.json` に
理由を記録し、`vendor` のチェックが警告します。`lib sync` を実行してから、もう一度エクスポートしてください。

## Tiny Tapeout - SKY130 analog

レイアウトのチェックは `tt-support-tools`(Apache-2.0)の事前チェックに倣っており、公式のピン表(`server/undine/data/tt_sky130A_analog.json`)を使います:
`prBoundary`(235/4)付きの、ちょうど 1x2 / 2x2 のプロジェクト領域。テンプレートのすべてのピンと電源ストライプが met4(71/20)とその pin 用途(71/16)で
決まった位置にあること。`VGND` / `VDPWR` の met4 ストライプ(1.2 um 以上、上下の端から 10 um 以内)。ピンの重なりがないこと。Metal 5 を使わないこと。
`ua[n]` が `analog_pins` の指定どおりにメタルにつながり、`info.yaml` に記述されていること。nwell と urpm の間隔。
事前チェックはトップセル自身のポリゴンを読むので、それと同じく、ピンと電源ストライプの pin 用途(71/16)と、ストライプを名付けるラベルは
トップセルだけから読みます。ハード化したマクロ自身の `VPWR` / `VGND` のストラップとピンのラベルはマクロのものです。タイルのピンではなく、
LEF にも入りません。

プロジェクト情報は、パネルの欄から取ります。欄は、チェックとエクスポートの要求の `params` です。`top_module`、`tiles`、
`analog_pins`、`title`、`author`、`description` と、`info.yaml` の pinout と `docs/info.md` のための次の欄があります:

| パラメータ | `info.yaml` での位置 | 値 |
|---|---|---|
| `ua` | `ua[0]` から `ua[5]` | `ua[0]` からの説明をカンマで区切ったもの。使うピンにはすべて説明が必要です。`analog_pins` より後のピンは空で書きます |
| `ui`、`uo`、`uio` | `ui[0]` から `ui[7]`、`uo[0]` から `uo[7]`、`uio[0]` から `uio[7]` | ピン 0 からの説明をカンマで区切ったもの。使わないピンは空の項目にします(`, , lock` は `uo[2]` だけを説明します)。空欄ならデジタルピンを使いません |
| `clock_hz` | `clock_hz` | `clk` の周波数(Hz)。0 から 1000000000 までの整数です(50 MHz なら `50000000`)。空欄なら 0 で、クロックなし |
| `language` | `language` | 既定は `Analog` で、空欄のときも `Analog` です。Tiny Tapeout は空でない任意の文字列を受け付けます(たとえば `Verilog`)。ただし `Wokwi`(Wokwi のプロジェクト)は Undine が拒否します |

HTTP API からは、ピンの説明をリスト(`["start", "", "mode"]`)、ピン番号ごとの対応(`{"0": "dout[0]", "7": "dout[7]"}`)、
ピンごとのキー(`"uo[3]": "lock"`)でも渡せます。リストや対応で渡す説明にはカンマを含められます。各説明は制御文字を含まない 1 行で 200 文字まで、
`language` は 64 文字までです。合わない値(9 個目の `uo` の説明、7 より大きいピン番号、単位付きの `clock_hz` など)は、
何が違うかを示すエラーで拒否します。レイアウトのチェックでもエクスポートでも同じです。`uses_vapwr` は常に `false` です。
Undine は 1.8 V のテンプレート向けにだけエクスポートし、`uses_vapwr: true` は拒否します。`docs/info.md` には、*How to test* の下に
クロックと、説明したすべてのピンの表を書きます。

- **サインオフ一式:** PDK のすべての KLayout デッキ(cf-precheck が実行するものを含む)、Magic の DRC、Magic のアンテナチェック
  ([アンテナチェック](#antenna-check)を参照)、KLayout による LVS(フラット、基板は `VGND`)と Magic + Netgen による LVS。パネルには各チェックの最新の結果と、それが今の設計に対する結果かどうか
  (変わった内容付きの `outdated`、または `not run`)を表示します。一式を実行すると、古いものと未実行のものだけを実行し、
  まったく同じ入力(設計、PDK、デッキ、ツールのバージョン、オプション)で実行済みのものはそのまま使います。**Rerun all** ですべてを実行し直します。
- **提出用バンドル**(`<project>/tapeout/<target>/<top>-<time>/`、zip も作成): 最上位セルの名前を変えた `gds/<top>.gds`、
  テンプレートの全ピンを含む `lef/<top>.lef`、ポートのスタブ `src/project.v` と `gds/<top>.v`、`info.yaml`、`docs/info.md`、
  そしてチェック結果、PDK とツールのバージョン、全ファイルの SHA-256 を記録した `report.json`。チェックに失敗しているものがあると、エクスポートは拒否されます。
  `report.json` には、エクスポートしたセルの内容ハッシュ(`layout`)とサインオフの状態(`signoff`)も入ります。各チェックについて、ジョブ、結果、
  エクスポートした設計に対して実行したものか(`fresh`)、それ以降に何が変わったかを記録します。
- Yosys による構文チェックと、シャトル自身の事前チェックは Undine には含まれません。これらは `manual` として報告し、`pass` にはしません。

### アンテナチェック { #antenna-check }

Magic の DRC も Tiny Tapeout の事前チェックも、アンテナ規則はチェックしません。それでも、テンプレートのピンやマクロの間から
ゲートへ入る長い配線は、製造中にゲート酸化膜を壊すことがあります。そこでサインオフ一式は **Magic antenna** を実行します。
Magic がレイアウトを抽出し、PDK の Magic のテクノロジファイルにあるアンテナ規則で `antennacheck` を実行します。sky130 では
規則は層ごとです(partial モデル)。ゲートにつながる導体ごとに、その面積とゲートの面積の比に上限があります。poly、li1、メタルでは
面積は側壁面積(周囲長 × 厚さ)で、上限は poly で 50、li1 で 75、met1 から met5 で 400 です。コンタクトとビアでは表面積で、
上限は 3(licon、mcon、via)と 6(via2 から via4)です。アンテナダイオード(`sky130_fd_sc_hd__diode_2`、
`sky130_fd_pr__diode_pw2nd_05v5`)のように拡散にもつながるネットも、チェックの対象です。テクノロジファイルのダイオードの項により、
上限がダイオードの面積に応じて上がります(`diode_2` が 1 つなら met1 で約 2770)。そのため、配線が十分に長ければダイオードがあっても違反になります。

違反が 0 件なら合格です。違反ごとに、ネット(配線が最上位セルに描かれている場合。サブセルの中だけにあるネットは名前なし)、
Magic が報告するプレーン(`metal1` ... `metal5`、`locali` など)、比と上限、ゲートを含む最上位セルのインスタンス(ゲートが最上位セル
自体に描かれている場合はなし)を示します。DRC の結果には違反ごとに 1 つのマーカーがゲートの上に出ます。`report.json` では、
`signoff` の `Magic antenna` の項目の `summary.violations` に一覧が入ります。直すには、ゲートの近くでネットにダイオードを置くか
(大きいものや複数でもかまいません)、ゲートの近くで層を変えて、長い配線をゲートに届く層より上の層に載せます。

タイルは単体でチェックします。チップ上でタイルの外にある配線は数えません。

`examples/make_tt_inverter.py` は、デモのインバータを入れたタイル(`tt_um_undine_inv`: `ua[0]` から `ua[1]` へのインバータ、電源ストライプ、
ビアのスタック)を作ります。これは上のチェックにすべて合格します。`tt_um_undine_inv` は公式の事前チェック(`tt-support-tools`、Magic の DRC、
KLayout の FEOL/BEOL/offgrid、ピン、境界、電源、アナログピン、Yosys のチェック)にもかけ、すべて合格しました。

## wafer.space - GF180MCU die

レイアウトは gf180mcuD のダイ全体です。wafer.space の事前チェックが受け付ける PDK は gf180mcuD だけです。
チェックは [gf180mcu-precheck](https://github.com/wafer-space/gf180mcu-precheck)(Apache-2.0)のレイアウトの手順に倣っています:

- PDK が gf180mcuD であること。事前チェックが固定している open_pdks のバージョン(`792ef670`)と違う場合は警告です。
- ダイが原点から始まり、**スロット**の寸法にちょうど一致すること:

    | スロット | ダイ (um) |
    |---|---|
    | 1x1 | 3932 x 5122 |
    | 0p5x1 | 1936 x 5122 |
    | 1x0p5 | 3932 x 2531 |
    | 0p5x0p5 | 1936 x 2531 |

- メタルが 5 層であること。Via5(82/0)と MetalTop(53/0)には何も置けません。
- ダイの周囲にシールリング(GUARD_RING_MK、167/5)があること。
- ダイ全体の密度。ダミーフィル(データタイプ 4)も描画として数え、COMP 25-70%、Poly2 14% 以上、Metal1-5 30% 以上です。
- **Chip-on-Board** では、4 つの ID セル(`gf180mcu_ws_ip__qrcode_id`、`__shuttle_id`、`__project_id`、`__marker`)が、
  それぞれプロジェクトテンプレートと同じ位置に 1 つずつあること。パッド開口もスロットのゴールデンパッドマスクを覆う必要がありますが、
  これはプラットフォームの事前チェックが照合するため、Undine では `manual` として報告します。

サインオフ一式は、事前チェックと同じく PDK のデッキを 3 回実行します:

- 密度、アンテナ、CUP を除いたメインのチェック
- `decks=density`
- `decks=antenna`

ほかに Magic の DRC と、セルに回路図があれば LVS も実行します。パッドリング、シールリング、フィルは wafer.space のプロジェクトテンプレート
(LibreLane)で作ります。Undine は結果をチェックしますが、これらは生成しません。

バンドルには `gds/<top>.gds`、`report.json`、`SUBMIT.md` が入ります。`SUBMIT.md` には、スロットに合わせた事前チェックのコマンドと、
[platform.wafer.space](https://platform.wafer.space) での手順を書いてあります。手順は、スロット(と CoB)を指定してプロジェクトを作り、
GDS のリンクを渡し、プラットフォームの事前チェックに合格したら提出する、の 3 つです。

## ChipFoundry - Caravel user project (SKY130)

レイアウトは、sky130A または sky130B の Caravel のユーザープロジェクト用ラッパーです。**ラッパー**として、デジタル(`user_project_wrapper`)か
アナログ(`user_analog_project_wrapper`)を選びます。チェックは [cf-precheck](https://github.com/chipfoundry/cf-precheck)(Apache-2.0)の
レイアウトの手順に倣っており、ラッパーの名前に変えたセルに対して行います:

- セル名に `#` や `/` がないこと。
- prBoundary(235/4)がユーザー領域 0,0 から 2920,3520 um にちょうど一致すること。クリアエリア密度のデッキはこの内側を測ります。
- 電源リングの外縁 (-43.63, -38.27) から (2963.25, 3557.95) um より外に何もないこと。
- **ラッパーの縁の XOR:** ユーザー領域の外にあるもの(ピンの突き出しと電源リング)が、Caravel の空ラッパーと同一であること。
  cf-precheck と同じく、ラベルは除き、ピンの図形は描画レイヤーとして扱います。また、左右の met5 と上下の met4 を消してから比べるので、
  ストラップがリングに入り込んでいてもかまいません。

    Undine は Caravel のファイルを同梱していないので、XOR には参照ファイルが必要です。
    [chipfoundry/caravel](https://github.com/chipfoundry/caravel) から `gds/user_project_wrapper_empty.gds.gz`(またはアナログ用)を
    ダウンロードし、サーバーが読めるディレクトリ(`--import-root`、既定はホームディレクトリ)に置いて、そのパスを **golden_gds** に入力します。
    指定しなければ XOR は `manual` になります。

- `verilog/rtl/user_defines.v` の GPIO の既定値と、io_oeb に対する CVC のチェックは `manual` です。cf-precheck が
  リポジトリと抽出したネットリストから読みます。

サインオフ一式では、cf-precheck が実行する sky130 のデッキ(FEOL、BEOL、offgrid、クリアエリア密度、ピンラベル、面積ゼロ)、
Magic の DRC、Magic の[アンテナチェック](#antenna-check)、LVS を実行します。

### ハード化したラッパーの LVS { #lvs-of-a-hardened-wrapper }

RTL からハード化したラッパーには回路図がありません。その LVS は、cf-precheck が `verilog/gl` と比べるのと同じく、レイアウトを
LibreLane の実行の電源付きネットリストと比べます。サインオフ一式は、レイアウトのセルを最上位とする終了済みの実行のうち、最終 GDS が
レイアウトの最上位セルを持つ最新のもの(インポートした実行)、なければ最新のものを選び、その `final/pnl/<top>.pnl.v` と、実行が
コピーしたマクロの `.pnl.v`(`macros/<flow>/`)を読んで、PDK の標準セル付きの SPICE にします(Magic + Netgen。これには KLayout の LVS は
実行しません)。インポートしていない後の実行がそれに取って代わることはありません。サインオフのパネルはその実行をチェックの参照として
示し、どの実行の GDS もレイアウトでないときは「its GDS is not this layout」と添えます。別の実行をインポートするとチェックは古くなります。
`POST .../netgen-lvs` に `librelane_run` を指定すると、別の実行と比べます。タイセルが駆動しない定数(`assign io_oeb[3] = 1'b0`)は
それだけのネットです。ラッパーの 2 つのポートを `assign` が 1 つのネットにする(`assign io_out[5] = io_out[4]`)と、チェックは
メッセージを出して止まります。Magic の抽出はそのネットに 2 つのラベルの一方の名前を付け、Netgen は両方のピンを対応させられないからです。
ポートはそれぞれ専用のバッファで駆動してください。

実行がレイアウトのためだけに加えるセル(fill、tap、decap、アンテナダイオード)は、マクロの中のものも含めて両側から除きます。
LibreLane のストリームアウトは、各マクロの標準セルのコピーに 2 文字のプレフィックスを付けます(`SB_sky130_fd_sc_hd__decap_3`)。
Undine はそれを PDK の名前で知っているので、物理セルは Magic 用のコピーで(KLayout 用のコピーでも)、設計自身のものと同じく
デバイスを失います。

比較はフラットです。マクロを 2 つ持つ RV32I マイコンの `user_project_wrapper`(708k デバイス、368k ネット)では、チェックに 38 分かかりました。Magic の抽出が 2 分、
Netgen の比較が 36 分です。参照の準備は最初の 1 回に 10 秒かかり、実行のネットリストが変わらないあいだは保持します。このチェックは
ほかと同じくバックグラウンドで、Magic + Netgen のジョブの各ステップの 3 時間の制限内で動く(それより短い独自の制限はありません)ので、
サインオフ一式はほかのチェックと一緒に開始します。それが動いているあいだに、ほかのチェックは終わります。

### マクロを持つ実行のインポート { #importing-a-run-with-macros }

マクロを配置した実行は、各マクロの標準セルのコピーを、そのプレフィックス付きでライブラリに持ち込みます。上の 2 つのマクロでは
`SB_` のセルが 99 個、`KW_` のセルが 44 個で、それぞれがレイアウトだけのセルになります(ライブラリはセルごとに 1 ファイルで保存します)。
インポートの応答はその数を示します(`stdcell_copies`)。マクロのセルを置き換えて後の実行をインポートすると、前の実行のセットはどこにも
配置されなくなります。応答はそれを挙げ(`unplaced_stdcell_copies`)、`prune: true`(`undine import --prune`)を付けたインポートはそれらの
コピーを削除します。削除するのは、どのセルも配置しておらず、フォルダにレイアウトしかない、プレフィックス付きの標準セルのコピーだけです。
PDK 自身の名前のセルを挙げたり削除したりすることはありません。

### リポジトリのツリー { #the-repository-tree }

**template** に、サーバー上の [chipfoundry/caravel_user_project](https://github.com/chipfoundry/caravel_user_project) の
チェックアウト(ラッパーのフローがハード化に使うもの)のパスを指定すると、バンドルには提出するリポジトリ `caravel_user_project/` も入ります:

- テンプレートのファイル。ただしその例の設計は除きます: `user_proj_example` の RTL、ビュー、OpenLane の設定、そのテスト
  (`verilog/dv/io_ports`、`la_test1`、`la_test2`、`mprj_stimulus`、`wb_port`、`dv/cocotb/user_proj_tests`。`cocotb_tests.py` からも除く)、
  それらをハード化して検証する CI のワークフロー
- エクスポートした GDS を `gds/user_project_wrapper.gds` として。ラッパーの LibreLane の実行(LVS が使うもの、または `run`)から、
  ラッパーとマクロの LEF、DEF、SDC、電源付きネットリスト(`verilog/gl/`)、SPEF、タイミングビュー
- `verilog/rtl/`: ラッパーの RTL と、ラッパーが配置したマクロを作った実行の各マクロのソース(依存関係の RTL を含む)、
  それらをマクロの実行の `VERILOG_FILES` の順に挙げる(2 つのマクロが共有するファイルは 1 回だけ)`uprj_netlists.v` と `verilog/includes/`
- `openlane/user_project_wrapper/config.json`: 実行の LibreLane の設定。パスはツリーの中に書き換えます
- cf-precheck の LVS のための、設計のネットリストを書いた `lvs/user_project_wrapper/lvs_config.json`
- `signoff/user_project_wrapper/`: 実行のメトリクス、解決済みの設定、STA の要約、LVS・DRC・アンテナのレポート、`OPENLANE_VERSION` と
  `PDK_SOURCES`。SDF とコーナーごとの
  タイミングレポートは実行に残します(数百 MB)
- `design_info.yaml` のクロックを実行のクロック周期に

あなたの設計に固有のものは、サーバー上のパスで渡します: **user_defines**(`verilog/rtl/user_defines.v`、GPIO の電源投入時のモード。
指定しないとテンプレートのものが残り、エクスポートが警告します)と **dv**(テストのディレクトリをカンマ区切りで。`verilog/dv/` にコピーし、
その Makefile が実行します)。エクスポートは、実行の GDS がエクスポートした最上位セルを持つことを確かめます(`cf_tree_run`。違えば警告)。
`report.json` はツリーを記録します(`caravel_user_project`): 実行、テンプレートのコミット、その Makefile がプリチェック用に
(`OPEN_PDKS_COMMIT`)とその LVS 用に(`OPEN_PDKS_COMMIT_LVS`)固定する open_pdks のコミット、ツリーの全ファイルの sha256(`files`)です。
ツリーのファイルはコピーで、実行のファイルへのリンクではありません。ツリーを編集しても、実行とバンドルの GDS はそのままです。zip と合わせて、
大きなマクロを持つラッパーでは数百 MB になります。

バンドルには `gds/<wrapper>.gds`、`report.json`、`SUBMIT.md` が入ります。ツリーがないとき、`SUBMIT.md` には `caravel_user_project` の
リポジトリで GDS の横に追加するファイルと、ChipFoundry CLI での 2 つの手順(`cf precheck` のあと `cf push`)を書いてあります。
ツリーがあるとき、`SUBMIT.md` には、ChipFoundry のイメージの中でプリチェックをローカルに実行する cf-precheck のコマンドを書いてあります
(`--magic-drc`、イメージにあるゴールデンの Caravel、テンプレートが固定する PDK のバージョンとその LVS が使うバージョン)。
`cf precheck` そのものは結果をアップロードします。Undine は cf-precheck を実行しません。ChipFoundry のコンテナ、2 つの PDK のバージョン、
1 時間以上が必要だからです。

## Layout hygiene only (any shuttle)

この対象は、上のどのシャトルにも向けない設計のために、どのシャトルにも必要な点をチェックします:

- 最上位セルが 1 つ
- データベース単位
- 面積ゼロの図形がない
- 原点
- 最上位メタル

sky130 の PDK では、サインオフ一式で Magic の[アンテナチェック](#antenna-check)も実行します。
