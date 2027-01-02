<!-- i18n-source: README.md sha256:c117e712273d1b28 -->
<!-- i18n-languages:start -->
[English](https://github.com/ApoorvSaxena0109/runthere/blob/main/README.md) · [繁體中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-TW.md) · [简体中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-CN.md) · 日本語 · [Español](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.es.md) · [한국어](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ko.md) · [Português (Brasil)](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.pt-BR.md)
<!-- i18n-languages:end -->

> これは README の日本語訳です。内容に違いがある場合は、英語版の README が正式なものです。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-dark.svg">
  <img alt="runthere" src="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-light.svg" width="320">
</picture>

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![リリース](https://img.shields.io/github/v/release/ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/runthere?cacheSeconds=3600)](https://pypi.org/project/runthere/)
[![ライセンス: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/pyproject.toml)
[![対応環境: Linux、macOS、Windows クライアント](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20client-blue.svg)](https://github.com/ApoorvSaxena0109/runthere#readme)

### コーディングエージェントに 2 台目のコンピューターを

runthere は、**コーディングエージェントがビルド、テスト、学習を、あなたが持つもう 1 台のコンピューターで実行できるようにする**コマンドラインツールです。短いコードで一度ペアリングするだけです。アカウントもクラウドも SSH サーバーも必要ありません。2 台のコンピューターは TLS で直接通信し、ワーカーは固定された証明書で確認されます。

```bash
# on both computers
uv tool install runthere

# on the other computer: shows a pairing code
runthere serve

# on this one: type the code once
runthere pair --ip ADDRESS
```

あとは、そこで何でも実行して、結果を持ち帰れます。

```bash
runthere run -o model/ -- python3 train.py
```

エージェントからも使えます。こう頼んでください。

> これをデスクトップで学習させて、モデルを持ち帰って。

エージェントは相手のコンピューターの構成を確認し、プロジェクトを送り、ジョブの終了を待って、結果を持ち帰ります。Claude Code、Codex、Cursor、Gemini CLI は、`runthere agent install` が書き込むスキルからコマンドを覚えます。相手のコンピューターでは、いつでもジョブを確認したり、止めたり、アクセスを取り消したりできます。

**runthere ではないもの:** サンドボックスではありません。`--docker` を付けない場合、ジョブは、ワーカーであなたのユーザーができることをすべて実行できます。

**なぜ `ssh` と `rsync` ではないのか。** その場合、除外リストを書くのも、接続が切れてもジョブを動かし続けるのも、何をコピーして戻すかを判断するのも、あなたかエージェントの仕事になります。`runthere run` は、よくある秘密情報のファイルを初めから除外し、ジョブをキューに入れ、接続がなくても実行を続け、その間にあなたが編集したファイルを上書きしません。ワーカーに SSH サーバーは必要ありません。

> **ステータス:** バージョン 0.1.6 です。コマンドは今後変わる可能性があります。Linux と macOS で動作し、Windows 用のクライアントもあります。

コンピューターが 1 台だけでも、1 分ほどでその 1 台の上で試せます。[クイックスタート](#クイックスタート)を参照してください。

![2 つのターミナル。デスクトップの runthere serve がペアリングコードを表示し、ノートパソコンの runthere pair がそのコードを受け取り、runthere run がデスクトップでテストを実行してレポートを持ち帰ります。](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo.svg)

*実際の出力です。1 台のコンピューター上の laptop と desktop という 2 つのコンテナの間で記録しました。行は "..." で省略している箇所があり、入力と間の速さは読みやすいように調整しています。*

![Linux コンピューターと MacBook。テストが Linux コンピューターで成功し、runthere check が Tailscale 経由で 2 台を比較し、runthere run がプロジェクトを送って同じテストを MacBook で実行し、test-report.txt を持ち帰ります。](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo-tailscale.svg)

*Linux デスクトップと MacBook という 2 台の別のコンピューターの間で、Tailscale 経由で実際に実行したものです。Tailscale のアドレスは隠してあり、ペアリングの手順は表示していません。手順の間の待ち時間を短くしたほかは、何も編集していません。*

## 目次

- [インストール](#インストール)
- [クイックスタート](#クイックスタート)
- [日常の使い方](#日常の使い方)
- [複数のマシン](#複数のマシン)
- [AI エージェントから使う](#ai-エージェントから使う)
- [安全性](#安全性)
- [ドキュメント](#ドキュメント)
- [コントリビューションとライセンス](#コントリビューションとライセンス)

## インストール

**両方**のマシンにインストールしてください。Python 3.9 以降が必要です。ワーカーには Linux か macOS が必要ですが、クライアントは [Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows) でもかまいません。[uv](https://docs.astral.sh/uv/) を使う場合:

```bash
uv tool install runthere
```

または [pipx](https://pipx.pypa.io/) を使う場合:

```bash
pipx install runthere
```

または [Homebrew](https://brew.sh/):

```bash
brew install ApoorvSaxena0109/tap/runthere
```

`runthere --version` で確認します。コマンドが見つからない場合は、`uv tool update-shell` か `pipx ensurepath` を実行して、新しいターミナルを開いてください。これらの方法では、[PyPI](https://pypi.org/project/runthere/) または Homebrew tap から最新のリリースがインストールされます。各バージョンの wheel とそのチェックサムは[リリースページ](https://github.com/ApoorvSaxena0109/runthere/releases)にもあります。[その他のインストール方法](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#install)。

## クイックスタート

**ワーカー**は作業を実行するマシンです。**クライアント**は手元で入力するマシンです。クライアントからワーカーに接続できる必要があります。同じネットワークにあるか、VPN を使ってください。(接続できないものの、ワーカーからクライアントへは SSH できる場合は、[SSH トンネル](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#when-the-client-cannot-reach-the-worker)を使ってください。)

コンピューターが 1 台だけの場合は、その 1 台の上で試せます。手順 1 で `runthere serve --bind 127.0.0.1` を、手順 2 で（2 つ目のターミナルで）`runthere pair --ip 127.0.0.1 --name trial` を実行します。手順 3 で表示される名前は、このコンピューター自身の名前になります。試し終わったら、`runthere forget trial` で保存したワーカーを削除できます。トークンを取り消す方法も表示されます。

### 1. ワーカー側: 共有を開始する

```bash
runthere serve
```

アドレスと、1 回だけ使えるペアリングコードが表示されます。

```text
runthere 0.1.6 is sharing this machine (laptop)
  address      192.168.1.42   port 7722
  isolation    none: jobs run as you
  fingerprint  0e0f51542e74c985...
  sleep        not held now; held while jobs run on mains power (sleep and idle)
  limits       output 100 MB a job, nice 10, jobs stop under 1024 MB of free disk, no new jobs on battery

    Pairing code:  DTWJ-KXTH

    Works once, for 10 minutes. Get another with `runthere code`.
    Whoever pairs with it gets access that ends after 30 days without use, at the latest 2027-06-22 08:02.

  On the other machine (install runthere there first):  runthere pair --ip 192.168.1.42
  If it cannot connect at all, allow TCP port 7722 through this machine's firewall.
```

そのまま起動しておくか、後で[バックグラウンドサービスとして一度設定](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#keep-the-worker-running)してください。

### 2. クライアント側: ペアリングする

ワーカーに表示されたアドレスを指定し、求められたらコードを入力します。

```bash
runthere pair --ip 192.168.1.42
```

`Paired.` と返され、アクセスがいつまで有効かが示されます。トークンは自動的に保存され、画面には表示されません。ほかの場所で必要なときは `runthere token` で表示できます。パスワードと同じように扱ってください。

ワーカーにすでに SSH でアクセスできる場合は、クライアントで `runthere setup user@host` を実行すると、これから行う内容を表示して確認を求めたうえで、手順 1 と 2 を実行します。これは[実験的な機能](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#both-ends-at-once-over-ssh-experimental)です。

### 3. クライアント側: 最初のジョブを実行する

```bash
mkdir -p ~/runthere-test && cd ~/runthere-test
runthere run -- uname -n
```

表示される名前はワーカーのもので、手元のマシンのものではありません。次に、ファイルを送ってワーカーで実行し、書き出されたファイルを取得してみます。

```bash
echo 'print("made on the worker", file=open("result.txt", "w"))' > job.py
runthere run -o result.txt -- python3 job.py
cat result.txt
```

Windows PowerShell やコマンド プロンプトでは、このうちいくつかの行はそのままでは動きません。[Windows 用の行](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows)を使ってください。

## 日常の使い方

以下はクライアントで、プロジェクトのフォルダー内で実行します。

| やりたいこと | 入力するコマンド |
|---|---|
| コマンドを実行して、ファイルやフォルダーを取得する | `runthere run -o dist/ -- make release` |
| ジョブが追加・変更したものをすべて取得する | `runthere run --changed -- make` |
| `&&` やパイプなどのシェル構文を使う | `runthere run -- sh -c 'make && make test'` |
| 前回の実行が終わった状態からビルドし直す | `runthere run --workspace --tail 30 -- make` |
| 時間のかかるジョブを開始して離れる | `runthere run --detach -- python3 train.py` |
| 後で結果を受け取る(開始時にジョブ ID が表示されます) | `runthere wait <job-id> -o checkpoints/` |
| このマシンとワーカーを比較する | `runthere check` |
| 自分のジョブを一覧する | `runthere jobs` |

- **送られるもの:** 現在のフォルダーです。2 回目以降は変更された分だけが送られます。`.git`、`.hg`、`.svn`、`node_modules`、仮想環境（`pyvenv.cfg` または `conda-meta/` ディレクトリを含むフォルダーも対象）、キャッシュ、および秘密情報を含むことが多いファイル（`.env`、`*.pem`、`*.key`、SSH 鍵、クラウド・パッケージレジストリ・データベースの認証情報）は除外されます。[全リスト](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#what-is-sent-to-the-worker)を参照してください。そのほかの秘密情報や鍵のファイルは、`.runthereignore` ファイルに書かない限りアップロードされます。名前が秘密情報らしい場合は、送る前に警告が出ます。`runthere run --dry-run` で、送られる内容を確認できます。
- **戻ってくるもの:** 指定したものだけです。その間に自分で変更したファイルは上書きされません。
- **ソフトウェア:** ジョブはワーカーにインストールされているものを使い、runthere は何もインストールしません。`node_modules` と仮想環境は送られないので、プロジェクトのパッケージはジョブの中でインストールします。例: `runthere run --workspace -- sh -c 'npm install && npm test'`。Python の場合は `runthere serve` の*前に*環境を有効化してください。または [Docker を使う](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#run-jobs-in-docker)こともできます。
- **Ctrl+C** はジョブをキャンセルします。ワーカーに接続できずキャンセルできない場合は、そのことを知らせます。接続が切れてもジョブはキャンセルされません。
- **ワーカーは引き続き使えます:** ジョブは低い優先度で実行され、出力量には上限があり、バッテリー駆動中のノートパソコンは新しいジョブを受け付けません(`serve --allow-battery` で変更できます)。[時間、ディスク、メモリ、CPU を制限する](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#limits-on-jobs)こともできます。
- **最後に決めるのはあなたです:** `runthere serve --approve` で起動すると、ジョブは、あなたがワーカーで `runthere worker approve` を使って内容を確認し、同意するまで待ちます。[エージェントがジョブを送る](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#approving-jobs)場合に便利です。
- **IP アドレスが変わっても**、ペアリングし直す必要はありません。`runthere find` はローカルネットワーク上のワーカーを証明書を手がかりに探し、`runthere address NAME new-ip` はアドレスを設定します。
- **スリープ中のワーカー**は、Wake-on-LAN が設定されていれば、同じネットワークにあるコンピューターから `runthere wake NAME --wait 60` で起こせます。[手順](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md#the-worker-is-asleep)はシステムによって異なり、Wi-Fi 経由では動作しないことがよくあります。

## 複数のマシン

作業させたい各マシンで `runthere serve` を実行し、クライアントからそれぞれとペアリングして名前を付けます。

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

ペアリングはコンピューターごとに保存されます。そのため、作業を送るコンピューター(エージェントが動くコンピューターなど)は、それぞれが個別に各ワーカーとペアリングし、`--name` で各ワーカーに名前を付けます。コードは 1 回しか使えません。ワーカーで `runthere code` を実行すると新しいコードが得られます。

`runthere check` はマシンごとに 1 行ずつ表示するので、そこから選べます。(この例は 1 台のテスト用コンピューター上の 2 つのワーカーによるものなので、数値は同じです。)

```text
* laptop   free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 1.81  memory 15.1 GB free of 15.7 GB  GPU none detected  runthere 0.1.6
    Finished jobs can be removed after 7 days.
  desktop  free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 1.81  memory 15.1 GB free of 15.7 GB  GPU none detected  runthere 0.1.6
    Finished jobs can be removed after 7 days.
  here                                   Linux x86_64  4 CPUs, load 1.81  memory 15.1 GB free of 15.7 GB  GPU none detected  runthere 0.1.6
For the link speed, tools and upload size of one: runthere check --host NAME
```

```bash
runthere run --host desktop -- uname -n
```

`--host` を指定しない場合は、デフォルトのマシンが使われます(`*` が付いているものです。`runthere use desktop` で変更できます)。runthere が勝手にマシンを選ぶことはありません。1 台のマシンがワーカーとクライアントを同時に兼ねることもできます。

## AI エージェントから使う

1. 上の手順のとおり、エージェントが動くすべてのコンピューターと各ワーカーのペアリングは自分で行います(`--name` で各ワーカーに名前を付けます)。コードやトークンをエージェントに扱わせないでください。
2. エージェントが動く各コンピューターで、同梱の指示書(「スキル」)をインストールします。

```bash
runthere agent install
```

3. ワーカー上で何かを実行するように依頼します。たとえば次の文を貼り付けます。

```text
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

スキルは、Claude Code、Codex、Cursor、Gemini CLI がスキルを探す場所に配置されます。その他のエージェント向けには、`runthere agent show` で内容を表示できます。プログラムから使う場合、`--json` は実行結果と次に実行すべきコマンドをまとめた 1 つのオブジェクトを出力し、`--max-wait` はエージェント側のコマンドタイムアウトより前に制御を返します。[エージェント向けガイド](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md)。

Claude Code では、同じスキルを代わりにプラグインとして追加することもできます: `/plugin install runthere --marketplace ApoorvSaxena0109/runthere`。`runthere` コマンドは別にインストールする必要があります。

MCP に対応したエージェントは、runthere をツールとして使うこともできます: `claude mcp add runthere -- runthere mcp`（[ほかのクライアント](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md#use-it-from-an-mcp-client)）。

## 安全性

- **トークンを持つ人は、ワーカー上であなたのユーザーとして任意のコマンドを実行できます**。これは SSH ログインと同じ権限です。その権限を与えてもよい相手やエージェントにだけ渡してください。
- ワーカーを `runthere serve --docker IMAGE` で起動しない限り、**サンドボックスはありません**。また、コンテナを使っても安全が保証されるわけではありません。
- **ワーカーは信頼できるネットワーク内に置いてください**。VPN か SSH トンネルでもかまいません。ポートをインターネットに公開しないでください。
- **結果は別のマシンから来たコードです**。ジョブが変更したものは、実行する前に中身を確認してください。
- **アクセスの取り消し**はワーカーで行います。`runthere tokens` でトークンを一覧し、`runthere revoke <token-id>` で 1 つを無効にします。ペアリングで得たアクセスは自動的にも失効します。30 日間使われなかった場合、または遅くともペアリングから 180 日後です(`serve --no-renew` を使うと 30 日固定になります)。
- ワーカー上で**何が実行されているかを確認して制御できます**。`runthere worker status` は誰がアクセスでき、何が実行中かを表示し、`runthere worker pause` は新しい作業を保留し、`cancel` はジョブを停止し、`log` は何が起きたかを表示します。`worker clean` はディスク容量を空け、`worker reset` は全員のアクセスを取り消してすべてのジョブデータを削除します。どちらも実行前に確認を求めます。
- **共有を停止する**には、`runthere serve` を実行しているターミナルで Ctrl+C を押すか、`runthere worker stop` を使います。
- **あなたが指示しない限り、バックグラウンドでは何も実行されません**。`runthere service install` は、あなたが同意した場合に、ターミナルなしでワーカーを動かし続けるようにします。`runthere service remove` でそれを削除できます。

[何が保護され、何が保護されないか](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md)。脆弱性は [SECURITY.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/SECURITY.md) に記載の方法で報告してください。

## ドキュメント

| ページ | 内容 |
|---|---|
| [はじめに](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md) | インストール、ペアリング、結果の取得、長時間のジョブ、Docker、トンネル、アンインストール |
| [トラブルシューティング](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md) | エラーメッセージとその対処方法 |
| [コマンドリファレンス](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md) | すべてのコマンド、オプション、終了コード、環境変数 |
| [AI エージェント](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md) | エージェントの設定と、できることの制限 |
| [セキュリティモデル](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md) | 保護の仕組み、限界、何がどこに保存されるか |
| [サンプル](https://github.com/ApoorvSaxena0109/runthere/tree/main/examples) | 実行できるスクリプト: ノートパソコンからのテスト、長時間のジョブ、ネットワークのないコンテナでのエージェントのコード実行 |

SSH だけではだめなのか気になる方へ: [runthere が追加するもの](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#why-not-just-ssh)。

## コントリビューションとライセンス

バグ報告と修正を歓迎します。[CONTRIBUTING.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CONTRIBUTING.md) と[行動規範](https://github.com/ApoorvSaxena0109/runthere/blob/main/CODE_OF_CONDUCT.md)をご覧ください。変更点は [CHANGELOG.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CHANGELOG.md) に記載しています。runthere が時間の節約になったら、GitHub でスターを付けていただくと、ほかの人が見つけやすくなります。

[![Contributors](https://contrib.rocks/image?repo=ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/graphs/contributors)

runthere は [Apache License 2.0](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE) で公開されています。直接の依存パッケージは [cryptography](https://github.com/pyca/cryptography) の 1 つだけで、パッケージマネージャーがインストールします。
