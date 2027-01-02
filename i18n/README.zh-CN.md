<!-- i18n-source: README.md sha256:c117e712273d1b28 -->
<!-- i18n-languages:start -->
[English](https://github.com/ApoorvSaxena0109/runthere/blob/main/README.md) · [繁體中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-TW.md) · 简体中文 · [日本語](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ja.md) · [Español](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.es.md) · [한국어](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ko.md) · [Português (Brasil)](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.pt-BR.md)
<!-- i18n-languages:end -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-dark.svg">
  <img alt="runthere" src="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-light.svg" width="320">
</picture>

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![发布版本](https://img.shields.io/github/v/release/ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/runthere?cacheSeconds=3600)](https://pypi.org/project/runthere/)
[![许可证：Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/pyproject.toml)
[![平台：Linux、macOS、Windows 客户端](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20client-blue.svg)](https://github.com/ApoorvSaxena0109/runthere#readme)

> 本文是译文。如与英文版 README 有出入，以英文版为准。

### 给你的编程智能体第二台电脑

runthere 是一个命令行工具，让**你的编程智能体在你的另一台电脑上运行构建、测试和训练**。用一个短配对码配对一次即可。无需账号、云服务，也无需 SSH 服务器：两台电脑通过 TLS 直接通信，并通过固定的证书确认工作机的身份。

```bash
# on both computers
uv tool install runthere

# on the other computer: shows a pairing code
runthere serve

# on this one: type the code once
runthere pair --ip ADDRESS
```

然后就可以在那台电脑上运行任何命令，并取回结果：

```bash
runthere run -o model/ -- python3 train.py
```

你的智能体也能使用它。直接说：

> 在我的台式机上训练这个，然后把模型拿回来。

它会查看另一台电脑的配置，发送项目，等待任务完成，再把结果带回来。Claude Code、Codex、Cursor 和 Gemini CLI 通过 `runthere agent install` 写入的 skill 学会这些命令。在另一台电脑上，你随时可以查看、停止它的任务，或撤销它的访问权限。

**它不是什么**：它不是沙箱。没有 `--docker` 时，任务能做你的用户在工作机上能做的任何事。

**为什么不直接用 `ssh` 和 `rsync`**？用它们的话，排除列表要由你或你的智能体来写，连接断开时要设法让任务继续运行，还要自己判断该把哪些文件复制回来。`runthere run` 默认不发送常见的机密文件，会让任务排队，没有连接时也让它继续运行，而且不会覆盖你在此期间编辑过的文件。工作机不需要 SSH 服务器。

> **状态**：版本 0.1.6，命令仍可能变化。支持在 Linux 和 macOS 上运行，并提供 Windows 客户端。

只有一台电脑？花一分钟就能在同一台电脑上试用：参见[快速开始](#快速开始)。

![两个终端：台式机上的 runthere serve 显示配对码；笔记本上的 runthere pair 输入配对码，然后 runthere run 在台式机上运行测试，并把报告带回来。](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo.svg)

*真实输出，录制于同一台电脑上名为 laptop 和 desktop 的两个容器。部分行用 "..." 做了省略；打字和停顿的节奏经过调整，便于阅读。*

![一台 Linux 电脑和一台 MacBook：测试在 Linux 电脑上通过，runthere check 通过 Tailscale 比较两台电脑，runthere run 把项目发过去，在 MacBook 上运行同样的测试，并把 test-report.txt 带回来。](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo-tailscale.svg)

*在两台不同的电脑（Linux 台式机和 MacBook）之间通过 Tailscale 实际运行的过程。Tailscale 地址已隐藏，也没有显示配对步骤；除了缩短各步骤之间的停顿之外，没有其他改动。*

## 目录

- [安装](#安装)
- [快速开始](#快速开始)
- [日常使用](#日常使用)
- [多台机器](#多台机器)
- [在 AI 智能体中使用](#在-ai-智能体中使用)
- [安全](#安全)
- [文档](#文档)
- [贡献与许可证](#贡献与许可证)

## 安装

**两台**机器上都要安装。需要 Python 3.9 或更新版本。工作机（worker）需要 Linux 或 macOS；客户端（client）还可以是 [Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows)。可以用 [uv](https://docs.astral.sh/uv/) 安装：

```bash
uv tool install runthere
```

也可以用 [pipx](https://pipx.pypa.io/)：

```bash
pipx install runthere
```

或者用 [Homebrew](https://brew.sh/)：

```bash
brew install ApoorvSaxena0109/tap/runthere
```

用 `runthere --version` 检查是否安装成功。如果提示找不到命令，运行 `uv tool update-shell` 或 `pipx ensurepath`，然后打开一个新终端。以上命令安装的是最新发布版本，来自 [PyPI](https://pypi.org/project/runthere/) 或 Homebrew tap。每个版本在[发布页面](https://github.com/ApoorvSaxena0109/runthere/releases)上还提供 wheel 包及其校验和。[其他安装方式](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#install)。

## 快速开始

**工作机**是实际干活的机器，**客户端**是你敲命令的机器。客户端必须能够访问到工作机：处于同一网络，或通过 VPN。（如果访问不到，但可以从工作机 SSH 到客户端，请使用 [SSH 隧道](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#when-the-client-cannot-reach-the-worker)。）

只有一台电脑时，可以在同一台电脑上试用：步骤 1 运行 `runthere serve --bind 127.0.0.1`，步骤 2（在第二个终端中）运行 `runthere pair --ip 127.0.0.1 --name trial`。这样步骤 3 打印的就是这台电脑自己的名称。之后，`runthere forget trial` 会删除保存的工作机，并打印撤销其令牌的方法。

### 1. 在工作机上：开始共享

```bash
runthere serve
```

它会打印出自己的地址和一个一次性配对码：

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

让它保持运行，或者以后[一次性将它设置为后台服务](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#keep-the-worker-running)。

### 2. 在客户端上：配对

使用工作机打印出的地址，并在提示时输入配对码：

```bash
runthere pair --ip 192.168.1.42
```

它会回复 `Paired.`，并告诉你访问权限的有效期。令牌会自动为你保存，不会显示出来；需要在别处使用时，可以用 `runthere token` 打印它，并应像对待密码一样对待它。

如果你已经能通过 SSH 访问工作机，可以在客户端上运行 `runthere setup user@host`，它会先说明将要执行的操作并征求你的同意，然后完成第 1 步和第 2 步。该功能目前是[实验性的](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#both-ends-at-once-over-ssh-experimental)。

### 3. 在客户端上：运行第一个任务

```bash
mkdir -p ~/runthere-test && cd ~/runthere-test
runthere run -- uname -n
```

打印出来的是工作机的名称，而不是当前这台机器的。现在发送一个文件，在那边运行它，再取回它写出的内容：

```bash
echo 'print("made on the worker", file=open("result.txt", "w"))' > job.py
runthere run -o result.txt -- python3 job.py
cat result.txt
```

在 Windows PowerShell 或命令提示符中，其中有些行照原样无法运行：请改用[适用于 Windows 的写法](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows)。

## 日常使用

在客户端上、于你的项目文件夹内运行这些命令。

| 要做什么 | 输入 |
|---|---|
| 运行命令并取回某个文件或文件夹 | `runthere run -o dist/ -- make release` |
| 取回任务新增或修改的所有内容 | `runthere run --changed -- make` |
| 使用 `&&` 或管道等 shell 语法 | `runthere run -- sh -c 'make && make test'` |
| 从上次运行停下的地方继续构建 | `runthere run --workspace --tail 30 -- make` |
| 启动一个耗时任务后离开 | `runthere run --detach -- python3 train.py` |
| 回头取结果（启动时会打印任务 ID） | `runthere wait <job-id> -o checkpoints/` |
| 比较本机与工作机 | `runthere check` |
| 查看你的任务 | `runthere jobs` |

- **发送什么**：当前文件夹；第一次之后只发送有变化的部分。`.git`、`.hg`、`.svn`、`node_modules`、虚拟环境（包括含有 `pyvenv.cfg` 或 `conda-meta/` 目录的文件夹）、缓存，以及通常含有机密信息的文件（`.env`、`*.pem`、`*.key`、SSH 密钥，以及云服务、软件包仓库和数据库的登录凭据）不会发送，参见[完整列表](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#what-is-sent-to-the-worker)。其他机密文件或密钥文件会照常上传，除非列在 `.runthereignore` 文件中；如果文件名看起来像机密，发送前会先发出警告。`runthere run --dry-run` 会显示将要发送的内容。
- **取回什么**：只取回你要求的内容。如果某个文件在此期间被你自己修改过，它不会被覆盖。
- **软件环境**：任务使用工作机上已安装的软件，runthere 不会安装任何东西。`node_modules` 和虚拟环境不会发送，因此由任务自己安装项目的依赖包，例如 `runthere run --workspace -- sh -c 'npm install && npm test'`。使用 Python 时，请在运行 `runthere serve` *之前*激活环境，或者[使用 Docker](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#run-jobs-in-docker)。
- **Ctrl+C** 会取消任务，如果连不上工作机而无法取消，也会告诉你。连接中断则不会取消任务。
- **工作机仍可正常使用**：任务以低优先级运行，输出量有上限，使用电池供电的笔记本不接收新任务（`serve --allow-battery` 可以改变这一点）。你还可以[限制时间、磁盘、内存和 CPU](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#limits-on-jobs)。
- **最后由你决定**：用 `runthere serve --approve` 启动时，每个任务都会等你在工作机上用 `runthere worker approve` 查看并同意之后才运行。[由智能体发送任务](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#approving-jobs)时特别有用。
- **IP 地址变了**也不需要重新配对：`runthere find` 会根据证书在本地网络中查找工作机，`runthere address NAME new-ip` 用来设置新地址。
- **休眠中的工作机**如果设置了网络唤醒（Wake-on-LAN），可以从同一网络中的电脑用 `runthere wake NAME --wait 60` 唤醒。[步骤](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md#the-worker-is-asleep)因系统而异，通过 Wi-Fi 往往不起作用。

## 多台机器

在每台要承担任务的机器上运行 `runthere serve`，然后在客户端上逐一配对并为它们命名：

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

配对信息按电脑分别保存，因此每一台发送任务的电脑（例如每一台运行智能体的电脑）都要自己与每个工作机配对，并分别用 `--name` 命名。配对码只能用一次：在工作机上运行 `runthere code` 可获得新的配对码。

现在 `runthere check` 会为每台机器显示一行，方便你挑选。（此示例来自同一台测试电脑上的两个工作机，所以数字相同。）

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

不加 `--host` 时使用默认机器（以 `*` 标记；用 `runthere use desktop` 更改）。runthere 从不替你选择机器。一台机器可以同时是工作机和客户端。

## 在 AI 智能体中使用

1. 按上文所述，自己将每一台运行智能体的电脑与每个工作机配对（用 `--name` 为各个工作机命名）。配对码和令牌不应交给智能体处理。
2. 在每一台运行智能体的电脑上，安装随附的指令文件（即 "skill"）：

```bash
runthere agent install
```

3. 让它在某台工作机上运行点什么，例如粘贴下面这段：

```text
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

该 skill 会安装到 Claude Code、Codex、Cursor 和 Gemini CLI 查找 skill 的位置；对于其他智能体，可用 `runthere agent show` 打印其内容。面向程序调用时，`--json` 返回一个对象，包含执行结果和下一步应运行的命令；`--max-wait` 可让命令在智能体自身的命令超时之前返回。[智能体使用指南](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md)。

在 Claude Code 中，也可以改用插件添加同一份 skill：`/plugin install runthere --marketplace ApoorvSaxena0109/runthere`。`runthere` 命令仍需单独安装。

支持 MCP 的智能体也可以把 runthere 当作工具使用：`claude mcp add runthere -- runthere mcp`（[其他客户端](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md#use-it-from-an-mcp-client)）。

## 安全

- **持有令牌的人可以用你的用户身份在工作机上运行任何命令**。这与 SSH 登录的权限相同。只把令牌交给你愿意授予这种权限的人和智能体。
- **没有沙箱**，除非你用 `runthere serve --docker IMAGE` 启动工作机；而且使用容器也并不能保证安全。
- **让工作机处于你信任的网络、VPN 或 SSH 隧道中**。不要将它的端口开放到互联网。
- **结果是来自另一台机器的代码**。凡是被任务改动过的内容，运行之前请先检查。
- **收回访问权限**（在工作机上操作）：`runthere tokens` 列出令牌，`runthere revoke <token-id>` 撤销其中一个。通过配对获得的访问权限也会自动失效：30 天未使用即失效，且最迟在配对 180 天后失效（`serve --no-renew` 则为固定的 30 天）。
- **查看和控制正在运行的内容**（在工作机上操作）：`runthere worker status` 显示谁有访问权限以及正在运行什么，`runthere worker pause` 暂缓执行新任务，`cancel` 停止某个任务，`log` 显示发生过什么。`worker clean` 释放磁盘空间，`worker reset` 撤销所有人的访问权限并删除全部任务数据；这两个命令都会先征求确认。
- **停止共享**：在运行 `runthere serve` 的终端中按 Ctrl+C，或使用 `runthere worker stop`。
- **除非你要求，否则不会有任何东西在后台运行**。`runthere service install` 在征得你同意后，让工作机无需终端即可持续运行；`runthere service remove` 将其移除。

[哪些受保护，哪些不受保护](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md)。请按 [SECURITY.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/SECURITY.md) 中的说明报告漏洞。

## 文档

| 页面 | 内容 |
|---|---|
| [入门指南](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md) | 安装、配对、结果、长时间任务、Docker、隧道、卸载 |
| [故障排查](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md) | 错误信息及应对方法 |
| [命令参考](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md) | 所有命令、选项、退出码和环境变量 |
| [AI 智能体](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md) | 配置智能体并限制它能做的事 |
| [安全模型](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md) | 防护措施、局限以及各类数据的存储位置 |
| [示例](https://github.com/ApoorvSaxena0109/runthere/tree/main/examples) | 可直接运行的脚本：从笔记本运行测试、长时间任务、在无网络的容器中运行智能体的代码 |

想知道为什么不直接用 SSH？看看 [runthere 多做了什么](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#why-not-just-ssh)。

## 贡献与许可证

欢迎提交错误报告和修复：请参阅 [CONTRIBUTING.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CONTRIBUTING.md) 和[行为准则](https://github.com/ApoorvSaxena0109/runthere/blob/main/CODE_OF_CONDUCT.md)。变更记录见 [CHANGELOG.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CHANGELOG.md)。如果 runthere 为你节省了时间，在 GitHub 上点一颗星可以帮助其他人找到它。

[![Contributors](https://contrib.rocks/image?repo=ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/graphs/contributors)

runthere 以 [Apache License 2.0](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE) 许可证发布。它唯一的直接依赖是 [cryptography](https://github.com/pyca/cryptography)，由你的包管理器安装。
