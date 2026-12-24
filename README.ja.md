<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/brand/nautra-cover-dark.png">
    <img src="./docs/assets/brand/nautra-cover.png" alt="Nautra" width="720">
  </picture>
</p>

<p align="center"><strong>WebAssembly のワークロードをビルドし、配布し、実行する。渡した権限だけで。</strong></p>

<p align="center">
  <a href="https://github.com/nautrahq/nautra/actions/workflows/ci.yml"><img src="https://github.com/nautrahq/nautra/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-6447f0.svg" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/status-pre--release-c679fc.svg" alt="Status: pre-release">
</p>

<p align="center">
  <a href="#クイックスタート">クイックスタート</a> ·
  <a href="#権限">権限</a> ·
  <a href="#サービス">サービス</a> ·
  <a href="#エージェントとツール">エージェント</a> ·
  <a href="#バックグラウンド実行">バックグラウンド</a> ·
  <a href="#イメージ">イメージ</a> ·
  <a href="#レジストリ">レジストリ</a> ·
  <a href="#現状">現状</a> ·
  <a href="https://nautrahq.github.io/nautra/">ドキュメント</a> ·
  <a href="./docs/adr/">設計</a> ·
  <a href="./LICENSE">ライセンス</a>
</p>

<p align="center">
  <a href="README.md"><img alt="English" src="https://img.shields.io/badge/English-d0d7de?style=flat-square"></a>
  <a href="README.ja.md"><img alt="日本語" src="https://img.shields.io/badge/%E6%97%A5%E6%9C%AC%E8%AA%9E-24292f?style=flat-square"></a>
</p>

```text
$ nautra build -t upper:v1 .
upper:v1  sha256:802fb65f45b0acc4f189fca1e7d3deb22aadf4f363c035a0bbdbdcc1969c04b5

$ nautra run upper:v1
nautra: this image asks for grants this run does not give: -v <dir>:/data  --allow-net api.example.com:443  -e API_TOKEN
Error: fs.read_text("/data/in.txt"): Bad file descriptor (os error 9)

$ nautra run -v ./data:/data upper:v1
copied 5 characters from /data/in.txt to /data/out.txt
```

Nautra は、Linux コンテナに対するコンテナエンジンの役割を、WebAssembly に対して担います。`.wasm` バイナリをイメージにまとめ、OCI レジストリで配布し、実行します。

コンテナとの違いは出発点です。コンテナはファイルシステムとネットワークを丸ごと持った状態から始まり、そこから制限をかけます。Wasm のワークロードは**何も持たない**状態から始まります。ディレクトリもネットワークも環境変数もなく、標準入力は閉じています。使えるのは `run` の行に書いたものだけです。デーモンもゲストカーネルも root も要りません。

開発元は [Aid-On](https://github.com/Aid-On) です。[Almide](https://github.com/almide/almide) で書かれ、[wasmtime](https://wasmtime.dev) の上で動きます。Nautra は [Porta](https://github.com/almide/porta) から派生しました。Porta はホストのカーネルでネイティブプロセスを閉じ込めます。Nautra が扱う単位は Wasm バイナリです。

このページは要約です。詳しくはドキュメント（英語）にあります。サイトは **<https://nautrahq.github.io/nautra/>**、元の Markdown は [docs/](docs/README.md) です。[クイックスタート](docs/get-started/quickstart.md)、[Docker から来た人向けの対応表](docs/guides/coming-from-docker.md)、Go や Rust での[ワークロードの作り方](docs/guides/workloads.md)、コマンドとファイルごとの[リファレンス](docs/reference/cli/README.md)があります。[examples/](examples/README.md) には Go と Rust で書いた例があります（フィルタ、画像変換、組み込みデータベース、HTTP サービス、エージェント用のツール）。データベースの例には、WASI 向けにビルドした SQLite と DuckDB そのものも含まれます。

## クイックスタート

リリースを使うか、ソースからビルドします。

**リリース。** [Releases](https://github.com/nautrahq/nautra/releases) に `nautra-linux-x86_64`、`nautra-linux-aarch64`、`nautra-macos-aarch64` のアーカイブとチェックサムの一覧があります。中のバイナリ 1 つがインストールのすべてです。次のスクリプトは、このマシン向けのアーカイブをダウンロードし、チェックサムの一覧と照合してから、`nautra` を `~/.local/bin` に置きます。

```bash
curl -fsSL https://raw.githubusercontent.com/nautrahq/nautra/main/scripts/install.sh | sh -s -- 0.8.0
```

Linux のバイナリは静的リンクで、動かすシステムのライブラリを必要としません。同じバイナリを入れたコンテナイメージが linux/amd64 と linux/arm64 向けにあります。

```bash
docker run --rm -v "$PWD:/w:ro" ghcr.io/nautrahq/nautra:0.8.0 run /w/hello.wasm
```

イメージに入っているのは、バイナリと証明書です。シェルは入っていないので、このイメージから始める Dockerfile は `COPY` でファイルを足します。それ以上のものが要る場合は、自分のベースイメージから始めて、このイメージの `/usr/local/bin/nautra` をコピーしてください。

リリースは当面プレリリースです。それぞれの環境でビルドし、統合テストを通したところまでが保証の範囲です。

**ソースから。** Rust 1.97 以降が必要です。

```bash
git clone https://github.com/nautrahq/nautra && cd nautra
bash scripts/install-almide.sh                       # 固定した Almide コンパイラを入れる
.tools/almide/almide build src/main.almd -o target/nautra
bash scripts/build-examples.sh                       # サンプルを target/wasm にビルドする
```

`.wasm` ファイルはそのまま実行できます。イメージにまとめてから実行することもできます。

```bash
target/nautra run target/wasm/hello.wasm tide        # hello, tide
target/nautra build -t hello:v1 target/wasm/hello.wasm
target/nautra run hello:v1 tide
target/nautra images
```

コアモジュール（WASI preview 1）とコンポーネント（WASI 0.2、0.3）のどれも実行できます。どれとして扱うかは、バイナリのヘッダで決まります。

## 権限

オプション1つが、1つのものを開きます。オプションはイメージ名の前に書きます。イメージ名より後ろはすべてワークロードの引数になります。

| オプション | 開くもの |
|---|---|
| `-v HOST:GUEST[:ro]` | ディレクトリ1つ。`GUEST` はワークロードから見える場所。`:ro` を付けると読み取りのみ |
| `-e NAME=VALUE`、`-e NAME` | 環境変数1つ。名前だけ書くとホストの値を渡す |
| `--allow-net HOST:PORT` | 接続先1つ。`HOST` だけ（すべてのポート）、アドレス、`10.0.0.0/8:PORT` のようなアドレスの範囲も書ける |
| `--allow-net *:443` | インターネット上の公開アドレスすべて（そのポートだけ）。このマシンやプライベートネットワークには届かない。`*` だけならすべてのポート。`public` と書いても同じ |
| `--secret NAME@HOST` | ホストの環境変数1つを、`HOST` への HTTP リクエストにだけ使わせる。ワークロードが持つのは身代わりの値で、本物は渡らない |
| `--auth SCHEME@HOST` | `HOST` への HTTP リクエスト。Nautra がホストの立場で1件ずつ認証する。ワークロードは何も持たない |
| `--audit FILE` | 何も開かない。この実行のネットワークに関する判定を、すべて `FILE` に追記する |
| `-p [ADDRESS:]PORT:PORT` | 公開するポート。Docker と同じ書き方で、前がこのマシンのポート、後ろがワークロード自身のポート。HTTP サービス（nautra が待ち受ける）は 80、自分で TCP を待ち受けるサーバはそれが bind するポートを書く（どのアドレスに bind しても、前に書いたこのマシンのアドレスとポートに置かれる）。アドレスを書かなければ、このマシンからの接続だけを受ける |
| `-i` | この端末の標準入力 |
| `-m 64m` | メモリの上限 |
| `--timeout 30s` | 制限時間。計算を続けているときも、相手の返事を待っているときも止める（終了コード 124） |
| `--fuel N` | 実行できる命令数の上限（終了コード 137） |
| `-w DIR` | 何も開かない。ワークロードが動き始めるディレクトリ。`-v` でマウントしたディレクトリの中でなければならない。ゲストには `initial-cwd` と `PWD` で伝える（[run](docs/reference/cli/run.md#description)） |

```text
$ nautra run target/wasm/dial.wasm 127.0.0.1 8080
Error: tcp_connect(127.0.0.1:8080): permission denied

$ nautra run --allow-net 127.0.0.1:8080 target/wasm/dial.wasm 127.0.0.1 8080
connected to 127.0.0.1:8080
```

ネットワークの許可は、ソケットにも、外向きの HTTP（`wasi:http`）にも同じように効きます。ソケットの場合、ホスト名はワークロードが動き出す前に1度だけ名前解決します。そのため、許可された名前の指す先をワークロードが後から変えることはできません。HTTP の場合は、URL に書かれたホスト名を許可と照合し、許可のない宛先へのリクエストは接続する前に拒否します。マウントしたディレクトリの外へは、`..` でもシンボリックリンクでも出られません。

名前だけで許可した宛先は、内側のアドレスには届きません。名前解決で得たアドレスはすべて、`public` が除く範囲と照合します。このマシン（`127.0.0.0/8`、`::1`）、プライベートネットワーク（`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`fc00::/7`）、リンクローカルのネットワークとクラウドのメタデータ（`169.254.0.0/16`、`fe80::/10`、`fd00:ec2::254`）、未指定アドレス（`0.0.0.0`、`::`）、そのほかの予約された範囲です。IPv6 の形で書いた IPv4 アドレス（`::ffff:127.0.0.1`）は、元の IPv4 アドレスとして扱います。これらの範囲のアドレスは除きます。ワークロードには知らせず、接続もしません。ソケットも HTTP も、確かめたアドレスに接続し、名前をもう一度解決することはありません。そのため、名前解決のたびに答えが変わる名前（DNS リバインディング）でも、確かめていないアドレスには届きません。除いたアドレスと、それで拒否したリクエストは、`--audit` の記録に残ります。

そうしたアドレスに接続させたいときは、アドレスそのもの、またはアドレスの範囲で許可します。

```text
$ nautra run --allow-net 127.0.0.1:8080 app.wasm                            # このマシンの 8080 番
$ nautra run --allow-net 10.0.0.0/8:5432 app.wasm                           # プライベートネットワークの 5432 番
$ nautra run --allow-net db.internal:5432 --allow-net 10.0.0.7:5432 app.wasm  # 名前と、その名前が指すアドレス
```

`*`（`public` と書いても同じです）は、インターネット上の公開アドレスを許可します。これらの範囲を除いたすべてのアドレスで、ソケットにも外向きの HTTP にも効きます。接続のたびに、つなぐ先のアドレスそのものを確かめます。そのため、内側のアドレスに解決される名前も、アドレスを直接書いた場合と同じように拒否します。こうして拒否した接続は、そのアドレスに届く許可の書き方と一緒に `--audit` の記録に残ります。Nautra は標準エラー出力にも1度だけ書き出します。

```text
$ nautra run --allow-net '*' target/wasm/dial.wasm 127.0.0.1 8080
nautra: 127.0.0.1:8080 is in 127.0.0.0/8, not on the public internet, and * and public reach only the public internet: to reach it, grant the address itself, --allow-net 127.0.0.1:8080, or a range that holds it, such as --allow-net 127.0.0.0/8:8080
Error: tcp_connect(127.0.0.1:8080): permission denied
```

内側のアドレスも含めて本当にすべてのアドレスを許可するときは、範囲として書きます。IPv4 は `0.0.0.0/0:PORT`、IPv6 は `::/0:PORT` です（ポートを書かなければすべてのポート）。

0.4.0 までのバージョンでは、`*` はこのマシンやプライベートネットワークも含めたすべてのアドレスに届き、`public` はソケットだけを開いていました。`*` でこのマシンに接続していた実行は、`--allow-net 127.0.0.1:8080` のようにアドレスを許可してください。以前と同じ意味をポート1つで使うなら `--allow-net 0.0.0.0/0:8080` です。

名前解決をするのは、許可された名前だけです。名前解決も、外へ出ていく通信だからです。名前を書かずにホストを許可した場合（`*`、`public`、`0.0.0.0/0`、`::/0`）は、どの名前も解決できます。外向きの HTTP も、どのホストにも送れます。ただし、つなぐのはホスト名を解決したアドレスのうち、許可に入るものだけです。

### 秘密の値

API を呼ぶワークロードには鍵が要ります。しかし鍵を持ったワークロードは、届く範囲のどこへでもそれを送れます。`--secret` は、この2つを切り離します。

```text
$ export API_TOKEN=real-token
$ nautra run --secret API_TOKEN@api.example.com app.wasm
```

ワークロードの中では、`API_TOKEN` は `nautra-secret-3f9a…` のような身代わりの値になります。ワークロードは、これを普段どおりのヘッダに入れて送ります。宛先が `api.example.com` なら、Nautra が身代わりを本物の値に差し替えます。身代わりをほかの宛先に送ろうとしたリクエストは拒否します。この指定は、そのホストへの HTTPS も開きます。開くのはそれだけです。なお、束縛先のホストは、その鍵を預ける相手として信頼することになります。

リクエストに鍵を載せるのではなく、鍵でリクエストごとに署名させたり、鍵から作ったトークンを求めたりするサービスもあります。その場合は `--auth` で宛先と方式を指定すると、そこへのリクエストすべてを、Nautra が送信の直前にホストの立場で認証します。

```text
$ export AWS_ACCESS_KEY_ID=… AWS_SECRET_ACCESS_KEY=…
$ nautra run --auth sigv4@bedrock-runtime.us-east-1.amazonaws.com agent.wasm
```

ワークロードは、認証のないエンドポイントに送るのと同じリクエストを送るだけで、身代わりの値も含めて何も持ちません。自分で `Authorization` ヘッダを付けても置き換えられます。別の事業者に向けるときに変えるのはこの1行で、プログラムは変わりません。

いまある方式は `sigv4` の1つです。AWS の Signature Version 4 で、S3 互換のストレージもこれを使います。リージョンとサービスは AWS のホスト名から読み取ります。それ以外のホストでは書いて指定し、鍵を持つホストの環境変数の接頭辞は `env` で指定します（書かなければ `AWS`）。

```text
$ nautra run --auth sigv4@objects.example.com,region=auto,service=s3,env=STORE app.wasm
```

認証情報は、ワークロードの環境には渡しません。署名はボディ全体を対象にするので、32 MiB を超えるリクエストは拒否します。方式は1つのファイルで足せます。方式とは何かは [ADR-0004](docs/adr/0004-signed-requests.md) にあります。

`--audit FILE` は、ネットワークに関する判定を1件につき1行の JSON で追記します。HTTP リクエストなら宛先・パス・ステータス・載せた秘密の名前・認証に使った方式を、拒否なら理由を、ソケットなら接続先を、名前解決なら名前を記録します。ヘッダの値、クエリ文字列、秘密の値は記録しません。

この行の形は決まっていて、ホストは自分の記録にそのまま読み込めます。どの行にも形のバージョンを表す `v` があり、バージョン 1 の形は JSON Schema の [`schemas/audit.v1.json`](schemas/audit.v1.json) です。CI では、統合テストで書かれたすべての行をこのスキーマで確かめます。同じバージョンの中では、フィールドと行の種類は増えるだけです。読む側は、知らないフィールドや種類を読み飛ばします。フィールドをなくすときや、意味を変えるときは、次のバージョンにして、スキーマも別のファイルにします（[監査記録のリファレンス](docs/reference/audit-record.md#a-fixed-format)）。

ワークロード自身の終了コードは、そのまま返します。`125` は、Nautra が実行を拒否したか、開始できなかったことを表します。

## サービス

HTTP ハンドラ（`wasi:http` の 0.2 か 0.3）を export するコンポーネントは、サービスとして動かせます。export するのは関数で、リクエストをどこから受けるかはホストが決めます。ポートは Docker と同じ書き方で公開します。前がこのマシンのポート、後ろがサービス自身のポートで、HTTP サービスの場合は 80（HTTP のポート）です。

```text
$ nautra run -p 8080:80 target/wasm/web.wasm
nautra: serving on http://127.0.0.1:8080

$ curl http://127.0.0.1:8080/tide/pool
GET /tide/pool from a wasm component
```

`-p 8080:80` は、このマシンのポート 8080 で、このマシンからの接続だけを受けます。後ろの 80 はサービス自身のポート（HTTP のポート）です。ほかのマシンからも受けるなら、`-p 0.0.0.0:8080:80` と明示します。リクエストは並行して処理します。`--timeout` はリクエスト1件ごとの制限時間です。サービスに渡る権限も通常の実行と同じで、既定では何も渡りません。Ctrl-C か SIGTERM で止まります。

## エージェントとツール

Nautra では、エージェントも普通のコンポーネントです。外の世界とのやり取りはすべて HTTP リクエストで、URL ごとの意味は Nautra が決めます。モデルは「秘密の値を束縛した、許可済みのホスト」です。ツールは `http://tools.nautra/` にある1つの [MCP](https://modelcontextprotocol.io) サーバとして見えます。この名前へのリクエストは Nautra の外に出ません。その先にある各ツールは別のイメージで、呼び出しごとに新しく起動し、それぞれ独自の権限で動きます。

ワークロードにどのツールを持たせるかは、ファイルに書きます。

```toml
# nautra.toml
[agent]
image = "ghcr.io/you/agent:v1"
env = ["MODEL_URL=https://api.example.com/v1/chat/completions"]
secrets = ["MODEL_KEY@api.example.com"]     # エージェントが持つのは身代わりの値
timeout = "2m"
max_tool_calls = 16

[tools.read_file]
image = "ghcr.io/you/fs-tools@sha256:…"     # ダイジェストで指定すれば固定になる
description = "Read a file from the workspace."
input = { type = "object", properties = { path = { type = "string" } }, required = ["path"] }
mounts = ["./workspace:/work:ro"]           # このツールだけの権限。エージェントには渡らない

[tools.upper]
image = "upper:v1"                           # 権限なし。計算しかできない
```

```text
$ nautra run -f nautra.toml "What does the note say?"
The note says: THE TIDE IS IN
```

このファイルに書けるのは、`run` の行に書けることだけです。各項目の `mounts`、`net`、`env`、`secrets`、`auth`、`timeout`、`memory`、`fuel` は同名のオプションと同じ意味で、同じパーサが読みます。ファイル内のパスは、ファイルの場所からの相対パスです。コマンドラインに書いたオプションは、`[agent]` の項目に追加されます。

ツールにできるのは、コマンドとして動くイメージです。呼び出しの引数を標準入力から JSON で受け取り、標準出力に書いた内容が結果になります。そのため、手で試せます。

```text
$ echo '{"text": "tide"}' | nautra run -i upper:v1
TIDE
```

引数は、ツールを起動する前にホスト側で `input` と照合します。拒否するときは何が違うかを返すので、モデルは呼び出しを直せます。ツールの `max_calls` と、エージェントの `max_tool_calls` は上限です。上限を超えた呼び出しにはエラーの結果を返し、何も実行しません。`--audit` を付けると、ツールの呼び出しも、ツール自身の通信も、同じファイルに記録します。

[`examples/agent`](examples/agent) に、Almide で書いた100行ほどのエージェントと、ツール2つがあります。

### 検査

検査は、運用する側が「同意すること」を求めるイメージです。呼ばれるたびに新しく起動し、独自の権限で動きます。何について聞かれているかは、標準入力から JSON で受け取ります。終了コード 0 が同意で、それ以外は拒否です。拒否のときは、出力した内容が理由になります。

```toml
[checks.only_notes]
image = "checks/only-notes:v1"
before = ["write_file"]                  # これらのツールの前に聞く。"*" は全ツール

[checks.has_summary]
image = "checks/has-summary:v1"
finish = true                            # これが認めるまで、実行は受理されない
mounts = ["./workspace:/work:ro"]        # エージェント経由ではなく、自分の目で確かめる
```

`before` を指定した検査には、ツールの名前と引数が渡ります。検査が拒否すると、ツールは実行されません。呼び出した側には、理由がエラーの結果として返ります。

`finish` を指定した検査は、ワークロードが終了コード 0 で終わったときに走ります。検査が拒否すると、実行は終了コード 4 で終わり、理由を表示します。ワークロードの「終わりました」は申告にすぎず、受理するのは検査です。エージェントが手を打てるうちに結果を知れるよう、同じ検査を `verify` というツールとしても渡します。`verify` は、検査が何に不満かを返します。

### エージェントをツールにする

ツールには、別のエージェントも指定できます。モデルもツールも独自に持つ、構成ファイル1つ分です。引数は `task` の1つだけです。

```toml
[tools.reviewer]
agent = "reviewer.toml"
description = "Review a proposed change independently."
```

呼ばれる側のエージェントには、呼んだ側のものは何も渡りません。会話も、秘密の値も、マウントも、ツールも渡りません。仕事を次へ渡せる深さは4段までです。

### 外部の MCP サーバ

外部の MCP サーバは、「そのサーバを呼ぶツールイメージ」としてエージェントに渡します。[`examples/tools/mcp_call.almd`](examples/tools/mcp_call.almd) が60行ほどの実例です。こうすると、サーバはほかの宛先と同じく「許可したホストと、束縛した秘密の値」で表せます。Nautra 自身は、そのサーバについて何も知る必要がありません。

```toml
[tools.search]
image = "ghcr.io/you/mcp-call:v1"
description = "Search the knowledge base."
env = ["MCP_URL=https://mcp.example.com/mcp", "MCP_TOOL=search"]
secrets = ["MCP_TOKEN@mcp.example.com"]
```

### エージェントを公開する

エージェントは、仕事を終えたら終了するワークロードです。エージェントの実行基盤が求めるのはサーバです。`[agent]` の横に `[invoke]` を書くと、エージェントを書き換えずに公開できます。POST 1 回が実行 1 回になり、リクエストの本文が標準入力に、標準出力がそのまま応答になります。

```toml
[agent]
image = "agent.wasm"
secrets = ["MODEL_KEY@api.example.com"]

[invoke]
listen = "8080"            # PORT（このマシンのみ）か ADDRESS:PORT
token = "DOOR_TOKEN"       # 認証する基盤の後ろに置くなら open = true
```

```console
$ nautra run -f nautra.toml
nautra: each POST runs the workload: http://127.0.0.1:8080/invocations
$ curl -H "Authorization: Bearer $DOOR_TOKEN" -d '{"prompt": "What does the note say?"}' localhost:8080/invocations
The note says: THE TIDE IS IN
```

リクエストをまたいで残るものはありません。パスは何でも受け付け、`GET /ping` には `{"status": "Healthy"}` を返します。ワークロードは WASI 0.1 のモジュールでも、WASI 0.2 か 0.3 のコマンドコンポーネントでもかまいません。どちらもサービスの起動時に一度だけコンパイルし、リクエストごとに新しいインスタンスを作ります。権限、ツール、期限はほかの実行と同じです。

`cgi = true` を書くと、リクエストの中身を CGI（RFC 3875）と同じ形で実行に渡し、POST 以外のメソッドも受け付けます。`REQUEST_METHOD`、`PATH_INFO`、`QUERY_STRING`、`CONTENT_TYPE`、`CONTENT_LENGTH`、それ以外のヘッダーは `HTTP_*` です（`Authorization` は渡しません）。実行は応答の先頭にヘッダーを書きます。ヘッダーの行、空行、本文の順です。`Status: 404 Not Found` でステータスを決めます（書かなければ 200、`Location` があれば 302）。ほかのヘッダーは書いたとおりに返します。ヘッダーのない応答は、そう書いた 502 になります。`cgi` を書かなければ、これまでと何も変わりません。

```toml
[invoke]
listen = "8080"
cgi = true
```

これは Amazon Bedrock AgentCore Runtime がコンテナに求める形です。コンテナに入れるものは [examples/platforms](examples/platforms/) にあります。詳しくは [ADR-0003](docs/adr/0003-platforms.md) を参照してください。

### 別の場所で動くエージェントにツールを公開する

これらのツールを使うエージェントは、Wasm である必要も、Nautra の下で動いている必要もありません。`[agent]` の代わりに `[mcp]` を書いた構成ファイルは、ツール群を MCP サーバとして公開します。

```toml
[mcp]
listen = "8000"            # PORT（このマシンのみ）か ADDRESS:PORT
token = "MCP_TOKEN"        # 呼び出し側のベアラートークンを持つホストの環境変数
audit = "calls.jsonl"

[tools.read_file]
image = "ghcr.io/you/read-file:v1"
mounts = ["./ws:/work:ro"]
```

```console
$ MCP_TOKEN=… nautra run -f tools.toml
nautra: tools published at http://127.0.0.1:8000/mcp
```

呼び出しの扱いは、実行の中から呼ばれたときと同じです。引数をスキーマで検査し、`before` の検査を先に通し、ツール自身の権限で新しいインスタンスを起動し、呼び出しを記録します。アドレスに届く相手は誰でもツールを呼べるので、このマシンの外に公開するときは、誰が呼べるかを必ず書きます。`token` を指定するか、Nautra の手前で基盤が認証する場合に限って `open = true` と書きます。リクエストは `POST /mcp` への JSON-RPC です。詳しくは [ADR-0003](docs/adr/0003-platforms.md) を参照してください。

### ネイティブコマンド

Nautra が閉じ込めるのは Wasm です。エージェントが git やコンパイラ、テストランナーのようなネイティブのプログラムを必要とするときは、ツールや検査の項目に `image` の代わりに `command` を書きます。Nautra はそれを、姉妹プロジェクト [Porta](https://github.com/almide/porta) のサンドボックスで閉じ込めます。このサンドボックスは Nautra に組み込まれているので、ほかに何もインストールする必要はありません。Porta は、ホストのカーネルでネイティブのプロセスを閉じ込めます。

```toml
[tools.git_log]
command = ["git", "log", "--oneline", "-5"]
description = "The last five commits."
mounts = ["./repo:ro"]

[checks.tests_pass]
command = ["cargo", "test", "--offline"]
finish = true
mounts = ["./repo"]
reads = "open"                           # ツールチェーンはマウントの外も読む
```

権限は Nautra の書き方で書き、Nautra がそれをサンドボックスへの依頼1つに変換します。既定の姿勢も Nautra のままです。ネットワークは書かなければ閉じています。読み取りは、`reads = "open"` と書かないかぎり、マウントとシステムのディレクトリに限ります。Wasm の項目と違う点が4つあります。ネイティブのプロセスは、閉じ込める対象として別物だからです。

- マウントは、ホストのディレクトリをその場所のまま見せます（`DIR` か `DIR:ro`）。ゲスト側のパスはありません。コマンドは、最初のマウント先を作業ディレクトリとして始まります。
- ネイティブのコマンドは、作業用の場所として `/tmp` にいつでも書き込めます。これはホスト自身の `/tmp` です。そこにあるディレクトリは読み取り専用にできないので、`/tmp` の下を `:ro` でマウントする項目は拒否します。書き換えられて困るものは `/tmp` に置かないでください。
- ネットワークは、ホスト名（HTTPS）かポートのどちらかで許可します。アドレスでは許可できず、両方を同時に書くこともできません。書かれたとおりにサンドボックスが守らせられない項目は、緩めて実行せずに拒否します。サンドボックスはポートをすべてのアドレスに対して開くので、ポートは IPv4 と IPv6 のすべてのアドレスを範囲で並べて許可します（`net = ["0.0.0.0/0:8080", "::/0:8080"]`）。`*` と `public` はインターネット上の公開アドレスを指しますが、サンドボックスはそれを他のアドレスと区別できないので、ここでは拒否します。
- `memory` と `fuel` は使えません。サンドボックスにしかない設定は、`porta = ["--max-procs", "200"]` のように書きます。使えるのは `--max-cpu`、`--max-procs`、`--max-file-size`、`--max-memory-mb`、`--allow-bind`、`--allow-unix`、`--deny-unix`、`--deny-read`、`--protect`、`--preset`、`--allow-root` です。

引数を標準入力から JSON で受け取り、標準出力が結果になる点は、Wasm のツールと同じです。コマンドは Nautra がもう1つ起動した自分自身の下で動き、そちらがサンドボックスを適用して終了を待ちます。サンドボックスの実体は、Linux では Landlock と seccomp と名前空間、macOS では `sandbox-exec` です。

### 記録、再生、再開

`--record FILE` を付けると、実行の境界を越えたやり取りを順番どおりに書き残します。外向きの HTTP リクエストとその応答、ツールの呼び出しとその結果が対象です。

```text
$ nautra run --record run.record -f nautra.toml "What does the note say?"
The note says: THE TIDE IS IN

$ nautra inspect run.record
record    run.record
wasm      sha256:…
run       -f nautra.toml What does the note say?
exchanges 5 (3 http, 2 tool)
state     finished, exit code 0

$ nautra replay run.record
The note says: THE TIDE IS IN
nautra: the run matches its record: 5 exchange(s) replayed, nothing sent
```

再生では、ワークロードをもう一度動かし、すべてのやり取りに記録から答えます。モデルは呼ばず、ツールも起動せず、鍵も要りません。ワークロードが、記録の次の項目と違うことを求めた場合は、記録から外れたと判断して終了コード 3 で終わります。つまり再生は、同じバイナリが同じ判断をするかどうかの検査にもなります。

途中で止まった実行は、`nautra run --resume FILE` で続けられます。記録済みのやり取りを再生し、その先は実際に実行して、記録に追記していきます。やり取りは、送る前に要求を、返ってきた後に応答を、と2段階で書きます。そのため、その間で止まった実行は、そこで止まったと分かります。そのやり取りが相手に届いたかどうかは分からないので、繰り返しません。その先へは再開しません。

記録は、作ったときのバイナリそのものに結び付いています。再生するときは、記録したときと同じディレクトリで実行します。記録にはワークロードが受け取った内容が入るので、実行と同じだけ機密です。ただし、リクエストヘッダは記録しないので、秘密の値は入りません。`--record` を付けた実行では、ストリームで返る応答も、まとめて1度にワークロードへ届きます。時計と乱数は記録しません。リクエストの内容がそれらに左右されるワークロードは、再生で記録から外れます。

## バックグラウンド実行

`-d` を付けると、バックグラウンドで実行して ID を表示します。裏でデーモンが動くわけではありません。実体は、端末を持たない Nautra のプロセスがもう1つ動いているだけです。Nautra がその実行について知っていることは、`~/.nautra/runs` の下のディレクトリにすべて入っています。

```text
$ nautra run -d --name web -p 8080:80 target/wasm/web.wasm
5e834c6e4266

$ nautra ps
ID            NAME  IMAGE                 STATUS   PORT            STARTED
5e834c6e4266  web   target/wasm/web.wasm  running  127.0.0.1:8080  2026-11-15T07:27:31Z

$ nautra logs web
nautra: serving on http://127.0.0.1:8080

$ nautra stop web
web
```

| | |
|---|---|
| `nautra run -d [--name NAME] [--rm] …` | バックグラウンドで始める。`--rm` を付けると、終わったときに記録を消す |
| `nautra ps [-a] [-q] [--json]` | 実行中のものを一覧する。`-a` で、終わったものと終わり方も出す |
| `nautra logs [-f] [-n LINES] RUN` | 標準出力と標準エラーに書かれた内容を出す。`-f` で、終わるまで追い続ける |
| `nautra inspect RUN` | どのプロセスか、どの行で始めたか、ログがどこにあるかを表示する |
| `nautra stop [-t 10s] RUN…` | SIGTERM を送り、待っても終わらなければ SIGKILL を送る |
| `nautra kill [-s SIGNAL] RUN…` | シグナルをすぐに送る |
| `nautra wait RUN…` | 終わるまで待ち、終了コードを出す |
| `nautra start RUN…`、`nautra restart RUN…` | 終わった実行を、始めたときと同じ行でもう一度始める。`restart` は実行中なら止めてから始める |
| `nautra rm [-f] RUN…` | 終わった実行の記録とログを消す。`-f` で、実行中なら止めてから消す |
| `nautra system prune [-f]` | 終わった実行をすべて消し、どのイメージからも使われていない blob を消す |

`RUN` には、名前、ID、ID の先頭部分のどれでも書けます。始めた直後に失敗した場合（ポートが使用中、マウント先がない、など）は、`ps` で探すまでもなく、`run -d` 自身が終了コードとともに報告します。バックグラウンドの実行は、マシンを止めれば終わります。自動では再開しません。クラッシュや再起動のあとも動かし続けたいサービスは、ホストが持っているスーパーバイザ（systemd など）に任せます。[HTTP サービスを動かす](docs/guides/http-service.md#keeping-it-running)を見てください。

## イメージ

イメージは、`.wasm` バイナリとその説明をまとめたものです。説明は `Nautrafile` に書きます。

```toml
wasm = "app.wasm"
description = "Uppercases /data/in.txt into /data/out.txt"

[run]
args = ["/data/in.txt", "/data/out.txt"]

[run.env]
LOG_LEVEL = "info"

[wants]                     # 実行時に渡してほしい権限
mounts = ["/data"]
net = ["api.example.com:443"]
env = ["API_TOKEN"]
```

`[wants]` はイメージの作者による申告で、許可ではありません。Nautra はこれを表示するだけです。表示するのは、`inspect` したときと、申告された権限を渡さずに `run` したときです。イメージが求めたからといって、何かが開くことはありません。

```text
$ nautra inspect upper:v1
name      upper:v1
digest    sha256:802fb65f45b0acc4f189fca1e7d3deb22aadf4f363c035a0bbdbdcc1969c04b5
wasm      sha256:e45630d64ca18182ead688724388cabc2a5958fb6fc1e835fd95ef2a8eb80d03
kind      module
size      19.3 kB
reach     files, environment
about     Uppercases /data/in.txt into /data/out.txt
args      /data/in.txt, /data/out.txt
env       LOG_LEVEL=info
asks for  -v <dir>:/data, --allow-net api.example.com:443, -e API_TOKEN
```

`reach` はバイナリの import から読み取った値で、そのバイナリが使いうるものの外枠を表します。ソケットを import していないバイナリは、どんな権限を渡されてもネットワークに届きません。

イメージは、標準の [OCI image layout](https://github.com/opencontainers/image-spec/blob/main/image-layout.md) として `~/.nautra/store` に保存します。場所は `$NAUTRA_HOME` で変えられます。形式は CNCF の [Wasm OCI Artifact](https://tag-runtime.cncf.io/wgs/wasm/deliverables/wasm-oci-artifact/) に合わせています。blob は読むたびにダイジェストと照合するので、ディスク上で書き換わったバイナリは実行されず、拒否されます。`SOURCE_DATE_EPOCH` を設定すると、同じ入力からは同じダイジェストができます。

| | |
|---|---|
| `nautra build [-t NAME] [-f Nautrafile] [PATH]` | イメージを作る。`PATH` は Nautrafile のあるディレクトリか、`.wasm` ファイル |
| `nautra images [-q] [--json]` | 一覧を出す。`-q` で名前だけを出す |
| `nautra inspect [--json] IMAGE\|FILE.wasm` | 中身、求めている権限、届きうる範囲を表示する |
| `nautra tag SOURCE NAME` | 別の名前を付ける |
| `nautra rmi IMAGE…` | 名前を消す。どこからも参照されなくなった blob も消す |

## レジストリ

```bash
nautra build -t ghcr.io/you/app:v1 .
nautra push ghcr.io/you/app:v1
nautra run ghcr.io/you/app:v1          # 初回は自動で pull する
nautra pull ghcr.io/you/app@sha256:…   # ダイジェストで固定する
```

OCI Distribution API に対応したレジストリなら、どれでも使えます。レジストリ名のない名前（`app:v1`）はローカル専用です。Nautra には既定のレジストリがないので、書かれていないレジストリに接続することはありません。pull したものは、ストアに入れる前にすべてハッシュを計算し、指定されたダイジェストと照合します。Wasm のレイヤーを持たないイメージ（Linux コンテナのイメージ）は拒否します。

ログインを求めるレジストリには、そのレジストリ用に保存したログイン情報で答えます。

```bash
echo "$TOKEN" | nautra login -u you --password-stdin ghcr.io
nautra logout ghcr.io
```

ログイン情報は、レジストリが受け付けることを確かめてから保存します。保存した情報は、そのレジストリにだけ送ります。保存先は `~/.nautra/auth.json` で、本人だけが読めるファイルです。暗号化はしていません。環境変数 `NAUTRA_USERNAME` と `NAUTRA_PASSWORD` の両方を設定すると、そのコマンドに限って、保存した情報の代わりにそちらを使います。パスワードにはレジストリのトークンも使えます。Docker Hub は `docker.io` と書きます。

## Linux で必要なもの

Linux のバイナリ（x86-64 と arm64）は静的にリンクしてあり、システムに何も求めません。root 権限、ケーパビリティ、KVM、デーモン、デーモンへのソケットは、どれも要りません。実行のたびに `nautra run` を1回起動するホストは、コードを実行させる前に、壁が保たれているかを確かめられます。

```bash
python3 scripts/host-check.py nautra --wasm サンプルのゲストを置いたディレクトリ
```

このスクリプトは、サンプルのゲスト `dial`、`env`、`files`、`spin` を、そうしたホストと同じ条件で動かします。条件は、読み書きできる `/workspace`、読み取り専用のディレクトリ、ネットワークの許可なし、環境変数なし、制限時間、`--audit` です。確かめるのは次の4つです。接続が拒否され、監査の記録に残ること。ワークロードに環境変数が見えないこと。`/workspace` の外に書き込みが届かないこと。制限時間で実行が止まること。`--unprivileged` を付けると、さらに次も確かめます。root ではないユーザーで、ケーパビリティを持たずに動いていること。`/dev/kvm` を使えないこと。strace で見て、どの実行も `/dev/kvm` を開かず、Unix ソケットに接続しないこと。実行の後に何も残っていないこと。

CI は、このチェックを `ubuntu-24.04`（x86-64）と `ubuntu-24.04-arm`（arm64）で動かします。ほかのグループに属さない新しいユーザーで、`/dev/kvm` を root 以外には閉じた状態で動かします（`scripts/host-check-unprivileged.sh`）。2つのアーキテクチャの結果は、1バイトも違わずに一致しなければなりません。リリースのワークフローも、配布する静的バイナリに対して同じチェックを動かします。

## 現状

**プレリリースです。** ここまでに書いた機能は動作し、macOS と、CI 上の Linux（x86-64 と arm64）で `scripts/integration.py` が検証しています。コマンドライン、Nautrafile、`nautra.toml`、ディスク上のストアは、今後のリリースの土台にするものです。ただし 1.0 までは、リリースでこれらを変えることがあります。変えたときは [CHANGELOG.md](CHANGELOG.md) に書きます。

どこまで試したか：

- **ワークロード。** 統合テストが動かしているのは Almide で書いたゲストです。Go（`GOOS=wasip1`）と Rust（`wasm32-wasip1`）のコアモジュール、Rust（`wasm32-wasip2`）のコンポーネントは、手で動かして確かめました。確かめたのは、ファイル、環境変数、標準入力、終了コードと、コンポーネントでのソケットです。
- **レジストリ。** push と pull は CI で `registry:2` に対して検証しています。ログインは、ログインを求めるレジストリ（直接と、トークン経由の両方）に対して検証しています。手では、`ghcr.io` の公開 Wasm イメージをログインなしで pull しました。Docker Hub、Quay、Amazon ECR Public、`gcr.io`、`mcr.microsoft.com`、`registry.k8s.io` では、トークンの取得とマニフェストの取得を、Linux イメージとして拒否されるところまで試しました。公開レジストリへの push はまだ試していません。
- **WASI 0.3** とその `wasi:http` は wasmtime でまだ実験的な扱いで、サービスの機能もその制約を受けます。

[ADR-0002](docs/adr/0002-agents.md) に書いたエージェント向けの機能は実装済みです。エージェントの実行基盤に載せる話は [ADR-0003](docs/adr/0003-platforms.md) にまとめています。Nautra 側の動作は Linux の x86-64 と arm64 で検証していますが、各基盤の上ではまだ動かしていません。

まだ無いもの：

- 再起動ポリシーと、マシン再起動後の自動再開。いまは、手で始め直す（`nautra restart`）か、ホストのスーパーバイザに任せます
- 公開したポートの TLS と HTTP/2
- 複数のワークロードをまとめて動かす機能（compose）と、その間のネットワーク
- 署名、来歴の証明、pull してよいものを決めるポリシー
- 認証情報ヘルパー。保存したログイン情報は、本人だけが読めるファイルです
- コンパイル結果のキャッシュ。バイナリは実行を始めるたびにコンパイルします
- Intel 版 macOS と Windows 向けのリリース

## ライセンス

Nautra のライセンスは [Apache License 2.0](LICENSE) です。名前とロゴの扱いは [TRADEMARKS.md](TRADEMARKS.md) で定めています。

## コントリビューション

[CONTRIBUTING.md](CONTRIBUTING.md) を見てください。コントリビューションはプロジェクトと同じライセンスで受け付けます。脆弱性は [SECURITY.md](SECURITY.md) の手順で非公開のまま報告してください。

## 名前

Nautra は、nautilus（オウムガイ）の naut- をもとにした造語です。ロゴのオウムガイは、殻の部屋を後ろから順に閉じていき、いちばん外側の部屋で暮らします。
