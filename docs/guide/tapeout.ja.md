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
  各チェックのジョブはプロジェクトのすべての実行から探すので、その後ほかのセルがいくつ実行しても、一式は見つかったままです。
- **提出用バンドル**(`<project>/tapeout/<target>/<top>-<time>/`、zip も作成): 最上位セルの名前を変えた `gds/<top>.gds`、
  テンプレートの全ピンを含む `lef/<top>.lef`、ポートのスタブ `src/project.v` と `gds/<top>.v`、`info.yaml`、`docs/info.md`、
  チェック結果、PDK とツールのバージョン、全ファイルの SHA-256 を記録した `report.json`、そして `SUBMIT.md`。`SUBMIT.md` には、これを使って
  テンプレートからプロジェクトのリポジトリを作る方法(何をコピーするか、パッケージのセルのライセンスを収める `vendor/`、テンプレートに
  残すもの)と、push する前に事前チェックを実行する方法を書きます。チェックに失敗しているものがあると、エクスポートは拒否されます。
- **GDS** の最上位セルはちょうど 1 つです。KLayout のコンテキスト情報(PCell とメタ情報を収める `$$$CONTEXT_INFO$$$` という構造)は
  書きません。KLayout はこれを隠しますが、事前チェックが使う gdstk は 2 つ目の最上位セルとして読み、*GDS top level not unique* で
  失敗します。`tt_top` は、エクスポートが書くとおりの GDS の最上位セルを、事前チェックと同じ読み方で数えます。設計自身のサブセル
  (ライブラリのセル、パッケージのマクロとその下のセル)は GDS では `<top>__<name>` という名前になります。シャトルのプロジェクトは
  1 つの GDS にまとめられ、別のプロジェクトが同じありふれた名前で中身の違うセルを持っているかもしれないからです。PDK の
  スタンダードセルと、PDK が生成した PCell のバリアントは名前を変えません。ライブラリの中のセルの名前も変わりません。書いたあと、
  エクスポートは GDS を読み戻してレイアウトと照合します(`gds_written`: 最上位セルが 1 つで、すべての層で図形とテキストが XOR で
  同じ)。一致しないときはバンドルを書きません。`report.json` には名前を変えたセルの一覧(`renamed_cells`)が入ります。
  チェックとその詳細はライブラリのセル名を使います。GDS の中の名前を見るのは `cellnames` だけで(32 文字を超える名前の注意では
  `<top>__` の部分を数えません)、`<top>__<name>` がすでにセルとしてあるために元のありふれた名前のままになるセルがあると警告します。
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

バンドルには `gds/<wrapper>.gds`、`report.json`、`SUBMIT.md` が入ります。`SUBMIT.md` には、`caravel_user_project` のリポジトリで GDS の横に
追加するファイルと、ChipFoundry CLI での 2 つの手順(`cf precheck` のあと `cf push`)を書いてあります。

## Layout hygiene only (any shuttle)

この対象は、上のどのシャトルにも向けない設計のために、どのシャトルにも必要な点をチェックします:

- 最上位セルが 1 つ
- データベース単位
- 面積ゼロの図形がない
- 原点
- 最上位メタル

sky130 の PDK では、サインオフ一式で Magic の[アンテナチェック](#antenna-check)も実行します。
