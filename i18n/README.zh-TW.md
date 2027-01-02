<!-- i18n-source: README.md sha256:f0851d2bba238d05 -->
<!-- i18n-languages:start -->
[English](https://github.com/ApoorvSaxena0109/runthere/blob/main/README.md) · 繁體中文 · [简体中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-CN.md) · [日本語](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ja.md) · [Español](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.es.md) · [한국어](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ko.md) · [Português (Brasil)](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.pt-BR.md)
<!-- i18n-languages:end -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-dark.svg">
  <img alt="runthere" src="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-light.svg" width="320">
</picture>

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![版本發布](https://img.shields.io/github/v/release/ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/runthere?cacheSeconds=3600)](https://pypi.org/project/runthere/)
[![授權條款：Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/pyproject.toml)
[![平台：Linux、macOS、Windows 用戶端](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20client-blue.svg)](https://github.com/ApoorvSaxena0109/runthere#readme)

> 本文是翻譯版本，內容以英文版 README 為準（請點最上方語言列的 English）。

### 給你的程式開發代理第二台電腦

**代理跑測試拖慢了你的筆電？拿到你的另一台電腦上跑。**

Claude Code 在它執行所在的機器上工作。有了 runthere，它也能使用你的另一台機器：有 GPU 的桌機、閒置的 Linux 主機或一台 Mac。配對一次之後，直接開口就行：

> 在我的桌機上訓練這個，然後把模型拿回來。

代理會查看那台機器的配備、把專案傳過去、等工作完成，再把結果帶回來。在另一台機器上，你隨時可以查看、停止它的工作，或撤銷它的存取權。不使用 Docker 時沒有沙箱：工作能做你的使用者在那台機器上能做的任何事。

runthere 是一個命令列工具，所以你也可以自己輸入指令。兩台機器透過 TLS 直接通訊，不需要帳號，也沒有代管服務。

```bash
runthere run -o model/ -- python3 train.py
```

> **目前狀態：** 版本 0.1.6；指令之後仍可能變動。可在 Linux 與 macOS 上執行，另有 Windows 用戶端。

![兩個終端機：桌機上的 runthere serve 顯示配對碼；筆電上的 runthere pair 輸入配對碼，接著 runthere run 在桌機上執行測試，並把報告帶回來。](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo.svg)

*實際輸出，錄自同一台電腦上名為 laptop 和 desktop 的兩個容器。部分行以 "..." 省略；打字與停頓的節奏經過調整，方便閱讀。*

## 目錄

- [安裝](#安裝)
- [快速開始](#快速開始)
- [日常使用](#日常使用)
- [多台機器](#多台機器)
- [讓 AI 代理使用](#讓-ai-代理使用)
- [安全性](#安全性)
- [文件](#文件)
- [貢獻與授權](#貢獻與授權)

## 安裝

**兩台**機器都要安裝。你需要 Python 3.9 以上版本。工作端（worker）必須是 Linux 或 macOS；用戶端（client）也可以是 [Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows)。可以用 [uv](https://docs.astral.sh/uv/) 安裝：

```bash
uv tool install runthere
```

或用 [pipx](https://pipx.pypa.io/)：

```bash
pipx install runthere
```

或者用 [Homebrew](https://brew.sh/)：

```bash
brew install ApoorvSaxena0109/tap/runthere
```

用 `runthere --version` 確認是否裝好。如果找不到這個指令，請執行 `uv tool update-shell` 或 `pipx ensurepath`，然後開一個新的終端機。上述方式安裝的是最新發布版本，來自 [PyPI](https://pypi.org/project/runthere/) 或 Homebrew tap。每個版本在[發布頁面](https://github.com/ApoorvSaxena0109/runthere/releases)上也都附有 wheel 檔和對應的校驗碼。[其他安裝方式](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#install)。

## 快速開始

**工作端**（worker）是實際做事的機器，**用戶端**（client）是你打字的機器。用戶端必須連得到工作端：位於同一個網路，或透過 VPN。（如果連不到，但你可以從工作端 SSH 到用戶端，請使用 [SSH 通道](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#when-the-client-cannot-reach-the-worker)。）

### 1. 在工作端：開始分享

```bash
runthere serve
```

它會印出自己的位址和一組一次性配對碼：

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

讓它保持執行，或之後[一次設定成背景服務](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#keep-the-worker-running)。

### 2. 在用戶端：配對

使用工作端印出的位址，並在被詢問時輸入配對碼：

```bash
runthere pair --ip 192.168.1.42
```

它會回應 `Paired.`，並告訴你存取權限的有效期限。權杖（token）會自動幫你存好，不會顯示出來；需要在別處使用時，可用 `runthere token` 印出，並應把它當作密碼看待。

如果你本來就能用 SSH 存取工作端，可以在用戶端執行 `runthere setup user@host`，它會先列出將要做的事並徵求你同意，然後完成步驟 1 和 2。此功能仍屬[實驗性質](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#both-ends-at-once-over-ssh-experimental)。

### 3. 在用戶端：執行第一個工作

```bash
mkdir -p ~/runthere-test && cd ~/runthere-test
runthere run -- uname -n
```

印出來的名稱是工作端的，而不是這台機器的。接著傳一個檔案過去、在那邊執行，再把它寫出的檔案取回來：

```bash
echo 'print("made on the worker", file=open("result.txt", "w"))' > job.py
runthere run -o result.txt -- python3 job.py
cat result.txt
```

在 Windows PowerShell 或命令提示字元中，其中有幾行照原樣無法執行：請改用[適用於 Windows 的寫法](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows)。

## 日常使用

以下指令在用戶端的專案資料夾裡執行。

| 想做的事 | 輸入 |
|---|---|
| 執行指令並取回某個檔案或資料夾 | `runthere run -o dist/ -- make release` |
| 取回工作新增或修改的所有內容 | `runthere run --changed -- make` |
| 使用 `&&` 或管線等 shell 語法 | `runthere run -- sh -c 'make && make test'` |
| 從上次執行停下的地方繼續建置 | `runthere run --workspace --tail 30 -- make` |
| 啟動長時間的工作後先離開 | `runthere run --detach -- python3 train.py` |
| 之後再回來取結果（啟動時會印出工作 ID） | `runthere wait <job-id> -o checkpoints/` |
| 比較這台機器和工作端 | `runthere check` |
| 查看你的工作 | `runthere jobs` |

- **會傳送什麼**：目前的資料夾；第一次之後只傳有變動的部分。`.git`、`.hg`、`.svn`、`node_modules`、虛擬環境（包括含有 `pyvenv.cfg` 或 `conda-meta/` 目錄的資料夾）、快取，以及通常含有機密資訊的檔案（`.env`、`*.pem`、`*.key`、SSH 金鑰，以及雲端服務、套件庫和資料庫的登入憑證）都不會傳送，請見[完整清單](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#what-is-sent-to-the-worker)。其他機密或金鑰檔案會照常上傳，除非列在 `.runthereignore` 檔案裡；如果檔名看起來像機密，傳送前會先發出警告。`runthere run --dry-run` 會顯示將要傳送的內容。
- **會拿回什麼**：只有你要求的東西。如果某個檔案在這段期間被你自己改過，它不會被覆蓋。
- **軟體**：工作使用工作端上已安裝的軟體。請在執行 `runthere serve` *之前*啟用虛擬環境，或[使用 Docker](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#run-jobs-in-docker)。
- **Ctrl+C** 會取消工作，若連不上工作端而無法取消，也會告訴你；連線中斷則不會取消工作。
- **工作端仍可照常使用**：工作以低優先權執行，輸出量有上限，使用電池供電的筆電不會接新工作（可用 `serve --allow-battery` 改變這點）。你也可以[限制時間、磁碟、記憶體和 CPU](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#limits-on-jobs)。
- **換了新的 IP 位址**不需要重新配對：`runthere find` 會依憑證在區域網路上尋找工作端，`runthere address NAME new-ip` 則用來設定新位址。

## 多台機器

在每台要負責做事的機器上執行 `runthere serve`，再從用戶端逐一配對並命名：

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

配對資料是每台電腦各自儲存的，因此每一台要送出工作的電腦（例如每一台執行代理的電腦）都要自己和每個工作端配對，並分別用 `--name` 命名。配對碼只能使用一次：在工作端執行 `runthere code` 可取得新的配對碼。

現在 `runthere check` 會為每台機器各顯示一行，方便你挑選。（這個範例來自同一台測試電腦上的兩個工作端，所以數字相同。）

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

不加 `--host` 時會使用預設機器（以 `*` 標示；可用 `runthere use desktop` 更改）。runthere 絕不會替你挑機器。同一台機器可以同時是工作端和用戶端。

## 讓 AI 代理使用

1. 依照上面的步驟，自己把每一台執行代理的電腦和每個工作端配對好（用 `--name` 為各個工作端命名）。代理不應該經手配對碼或權杖。
2. 在每一台執行代理的電腦上，安裝內附的操作說明（即一個「skill」）：

```bash
runthere agent install
```

3. 請它在某個工作端上執行點什麼，例如貼上這段：

```text
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

這個 skill 會放到 Claude Code、Codex、Cursor 和 Gemini CLI 尋找 skill 的位置；`runthere agent show` 可以把它印出來，供其他代理使用。對程式而言，`--json` 會回傳一個物件，包含執行結果和下一個該執行的指令；`--max-wait` 則讓指令在代理自身的指令逾時之前先返回。[代理使用指南](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md)。

## 安全性

- **持有權杖的人可以在工作端上以你的使用者身分執行任何指令**。這和 SSH 登入的權力相同。只把權杖交給你願意給予這種權力的人和代理。
- **沒有沙箱**，除非你用 `runthere serve --docker IMAGE` 啟動工作端；而使用容器同樣不能保證安全。
- **請讓工作端留在你信任的網路**、VPN 或 SSH 通道中。不要把它的連接埠開放到網際網路。
- **結果是來自另一台機器的程式碼**。凡是被工作改動過的內容，執行之前請先檢查。
- **收回存取權限**要在工作端操作：`runthere tokens` 列出所有權杖，`runthere revoke <token-id>` 撤銷其中一個。透過配對取得的存取權限也會自行失效：30 天未使用即失效，且最遲在配對後 180 天失效（`serve --no-renew` 則固定為 30 天）。
- **查看並控制正在執行的內容**，在工作端操作：`runthere worker status` 顯示誰有存取權限以及正在執行什麼，`runthere worker pause` 暫緩新工作，`cancel` 停止某個工作，`log` 顯示發生過的事。`worker clean` 釋放磁碟空間，`worker reset` 撤銷所有人的存取權限並刪除全部工作資料；這兩者都會先詢問。
- **停止分享**：在執行 `runthere serve` 的終端機按 Ctrl+C，或執行 `runthere worker stop`。
- **除非你要求，否則不會有任何東西在背景執行**。`runthere service install` 會在徵得你同意後，讓工作端不需要終端機也能持續執行；`runthere service remove` 則將它移除。

[哪些受到保護、哪些沒有](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md)。回報安全漏洞請依照 [SECURITY.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/SECURITY.md) 的說明。

## 文件

| 頁面 | 內容 |
|---|---|
| [入門指南](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md) | 安裝、配對、取回結果、長時間工作、Docker、通道、解除安裝 |
| [疑難排解](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md) | 錯誤訊息與處理方式 |
| [指令參考](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md) | 所有指令、選項、結束代碼和環境變數 |
| [AI 代理](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md) | 設定代理並限制它能做的事 |
| [安全模型](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md) | 保護措施、限制，以及哪些資料存放在哪裡 |
| [範例](https://github.com/ApoorvSaxena0109/runthere/tree/main/examples) | 可直接執行的指令稿：從筆電跑測試、長時間工作、在沒有網路的容器中執行代理寫的程式碼 |

想知道為什麼不直接用 SSH？看看 [runthere 多做了什麼](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#why-not-just-ssh)。

## 貢獻與授權

歡迎回報錯誤和提交修正：請參閱 [CONTRIBUTING.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CONTRIBUTING.md) 和[行為準則](https://github.com/ApoorvSaxena0109/runthere/blob/main/CODE_OF_CONDUCT.md)。變更紀錄列在 [CHANGELOG.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CHANGELOG.md)。

[![Contributors](https://contrib.rocks/image?repo=ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/graphs/contributors)

runthere 以 [Apache License 2.0](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE) 授權發布。唯一的直接相依套件是 [cryptography](https://github.com/pyca/cryptography)，由你的套件管理器安裝。
