<!-- i18n-source: README.md sha256:c117e712273d1b28 -->
<!-- i18n-languages:start -->
[English](https://github.com/ApoorvSaxena0109/runthere/blob/main/README.md) · [繁體中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-TW.md) · [简体中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-CN.md) · [日本語](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ja.md) · [Español](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.es.md) · 한국어 · [Português (Brasil)](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.pt-BR.md)
<!-- i18n-languages:end -->

> 이 문서는 README의 한국어 번역본입니다. 내용에 차이가 있을 경우 영어 README가 공식 문서입니다.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-dark.svg">
  <img alt="runthere" src="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-light.svg" width="320">
</picture>

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![릴리스](https://img.shields.io/github/v/release/ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/runthere?cacheSeconds=3600)](https://pypi.org/project/runthere/)
[![라이선스: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/pyproject.toml)
[![지원 환경: Linux, macOS, Windows 클라이언트](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20client-blue.svg)](https://github.com/ApoorvSaxena0109/runthere#readme)

### 코딩 에이전트에게 두 번째 컴퓨터를

runthere는 **코딩 에이전트가 여러분이 소유한 다른 컴퓨터에서 빌드, 테스트, 학습을 실행할 수 있게 해주는** 명령줄 도구입니다. 짧은 코드로 한 번만 페어링하면 됩니다. 계정도, 클라우드도, SSH 서버도 필요 없습니다. 두 컴퓨터는 TLS로 직접 통신하며, 워커는 고정된 인증서로 확인합니다.

```bash
# on both computers
uv tool install runthere

# on the other computer: shows a pairing code
runthere serve

# on this one: type the code once
runthere pair --ip ADDRESS
```

이제 그 컴퓨터에서 무엇이든 실행하고 결과를 가져올 수 있습니다.

```bash
runthere run -o model/ -- python3 train.py
```

에이전트도 사용할 수 있습니다. 이렇게 요청하세요.

> 이걸 내 데스크톱에서 학습시키고 모델 파일을 가져와 줘.

에이전트는 상대 컴퓨터의 사양을 확인하고, 프로젝트를 보내고, 작업이 끝날 때까지 기다린 뒤 결과를 가져옵니다. Claude Code, Codex, Cursor, Gemini CLI는 `runthere agent install`이 설치하는 스킬에서 명령어를 배웁니다. 상대 컴퓨터에서는 언제든 작업을 지켜보거나, 멈추거나, 접근을 끊을 수 있습니다.

**runthere가 아닌 것:** 샌드박스가 아닙니다. `--docker` 없이는 작업이 워커에서 여러분의 사용자 계정이 할 수 있는 모든 일을 할 수 있습니다.

**왜 `ssh`와 `rsync`가 아닌가요?** 그 경우에는 제외 목록을 작성하고, 연결이 끊겨도 작업을 계속 실행하고, 무엇을 다시 복사해 올지 판단하는 일을 여러분이나 에이전트가 해야 합니다. `runthere run`은 흔한 비밀 파일을 기본적으로 제외하고, 작업을 대기열에 넣고, 연결이 없어도 계속 실행하며, 그동안 여러분이 편집한 파일을 덮어쓰지 않습니다. 워커에는 SSH 서버가 필요 없습니다.

> **상태:** 버전 0.1.6입니다. 명령어는 앞으로 바뀔 수 있습니다. Linux와 macOS에서 실행되며, Windows 클라이언트를 지원합니다.

컴퓨터가 한 대뿐인가요? 그 컴퓨터에서 1분이면 시험해 볼 수 있습니다. [빠른 시작](#빠른-시작)을 참고하세요.

![두 개의 터미널: 데스크톱의 runthere serve가 페어링 코드를 표시하고, 노트북에서 runthere pair로 코드를 입력한 뒤 runthere run으로 데스크톱에서 테스트를 실행하고 리포트를 가져옵니다.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo.svg)

*한 컴퓨터 위의 laptop과 desktop이라는 두 컨테이너 사이에서 기록한 실제 출력입니다. 긴 줄은 "..."로 줄였고, 입력과 대기 시간은 읽기 편하게 조정했습니다.*

![Linux 컴퓨터와 MacBook: 테스트가 Linux 컴퓨터에서 통과하고, runthere check가 Tailscale을 통해 두 컴퓨터를 비교하고, runthere run이 프로젝트를 보내 같은 테스트를 MacBook에서 실행한 뒤 test-report.txt를 가져옵니다.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo-tailscale.svg)

*서로 다른 두 컴퓨터인 Linux 데스크톱과 MacBook 사이에서 Tailscale을 통해 실제로 실행한 모습입니다. Tailscale 주소는 가렸고 페어링 단계는 보여주지 않습니다. 단계 사이의 대기 시간을 줄인 것 외에는 아무것도 편집하지 않았습니다.*

## 목차

- [설치](#설치)
- [빠른 시작](#빠른-시작)
- [일상적인 사용](#일상적인-사용)
- [여러 컴퓨터](#여러-컴퓨터)
- [AI 에이전트에서 사용하기](#ai-에이전트에서-사용하기)
- [보안](#보안)
- [문서](#문서)
- [기여 및 라이선스](#기여-및-라이선스)

## 설치

**두 컴퓨터 모두**에 설치하세요. Python 3.9 이상이 필요합니다. 워커는 Linux 또는 macOS여야 하며, 클라이언트는 [Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows)도 됩니다. [uv](https://docs.astral.sh/uv/):

```bash
uv tool install runthere
```

또는 [pipx](https://pipx.pypa.io/):

```bash
pipx install runthere
```

또는 [Homebrew](https://brew.sh/)로 설치하세요:

```bash
brew install ApoorvSaxena0109/tap/runthere
```

`runthere --version`으로 확인하세요. 명령어를 찾을 수 없다면 `uv tool update-shell` 또는 `pipx ensurepath`를 실행한 뒤 새 터미널을 여세요. 위 명령들은 [PyPI](https://pypi.org/project/runthere/) 또는 Homebrew 탭에서 최신 릴리스를 설치합니다. 각 버전의 wheel과 체크섬은 [릴리스 페이지](https://github.com/ApoorvSaxena0109/runthere/releases)에도 있습니다. [다른 설치 방법](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#install).

## 빠른 시작

**워커**는 실제 작업을 수행하는 컴퓨터이고, **클라이언트**는 여러분이 명령어를 입력하는 컴퓨터입니다. 클라이언트가 워커에 접속할 수 있어야 합니다(같은 네트워크 또는 VPN). (직접 접속할 수 없지만 워커에서 클라이언트로 SSH 접속이 가능하다면 [SSH 터널](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#when-the-client-cannot-reach-the-worker)을 사용하세요.)

컴퓨터가 한 대뿐이라면 그 컴퓨터에서 시험해 볼 수 있습니다. 1단계에서 `runthere serve --bind 127.0.0.1`을, 2단계에서는 (두 번째 터미널에서) `runthere pair --ip 127.0.0.1 --name trial`을 실행하세요. 그러면 3단계에서 출력되는 이름은 이 컴퓨터 자신의 이름입니다. 시험이 끝나면 `runthere forget trial`이 저장된 워커를 삭제하고 토큰을 취소하는 방법을 출력합니다.

### 1. 워커에서: 공유 시작하기

```bash
runthere serve
```

주소와 일회용 페어링 코드가 출력됩니다.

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

그대로 켜 두거나, 나중에 [백그라운드 서비스로 한 번만 설정](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#keep-the-worker-running)할 수 있습니다.

### 2. 클라이언트에서: 페어링하기

워커에 출력된 주소를 입력하고, 코드 입력 요청이 뜨면 페어링 코드를 입력하세요.

```bash
runthere pair --ip 192.168.1.42
```

`Paired.`라는 메시지와 함께 접근 권한이 언제까지 유지되는지 표시됩니다. 토큰은 자동으로 저장되며 화면에 표시되지 않습니다. 다른 곳에서 필요할 때는 `runthere token`으로 출력할 수 있으며, 비밀번호처럼 다뤄야 합니다.

이미 워커에 SSH로 접속할 수 있다면, 클라이언트에서 `runthere setup user@host`를 실행해 할 일을 미리 확인하고 승인한 뒤 1단계와 2단계를 한 번에 진행할 수 있습니다. 이 기능은 [실험적 기능](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#both-ends-at-once-over-ssh-experimental)입니다.

### 3. 클라이언트에서: 첫 작업 실행하기

```bash
mkdir -p ~/runthere-test && cd ~/runthere-test
runthere run -- uname -n
```

출력되는 이름은 현재 컴퓨터가 아니라 워커의 이름입니다. 이제 파일을 보내서 워커에서 실행하고 결과를 가져와 보세요.

```bash
echo 'print("made on the worker", file=open("result.txt", "w"))' > job.py
runthere run -o result.txt -- python3 job.py
cat result.txt
```

Windows PowerShell이나 명령 프롬프트에서는 일부 명령어가 그대로 동작하지 않습니다. [Windows용 명령어](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows)를 참고하세요.

## 일상적인 사용

클라이언트의 프로젝트 폴더 안에서 아래 명령어들을 실행하세요.

| 하려는 작업 | 입력할 명령어 |
|---|---|
| 명령어를 실행하고 파일이나 폴더 가져오기 | `runthere run -o dist/ -- make release` |
| 작업이 추가하거나 바꾼 모든 파일 가져오기 | `runthere run --changed -- make` |
| `&&`나 파이프 같은 셸 문법 사용하기 | `runthere run -- sh -c 'make && make test'` |
| 지난 실행이 멈춘 지점부터 다시 빌드하기 | `runthere run --workspace --tail 30 -- make` |
| 오래 걸리는 작업을 시작하고 나가기 | `runthere run --detach -- python3 train.py` |
| 작업 결과 받으러 돌아오기(작업 ID가 출력됨) | `runthere wait <job-id> -o checkpoints/` |
| 현재 컴퓨터와 워커 비교하기 | `runthere check` |
| 작업 목록 보기 | `runthere jobs` |

- **전송되는 파일:** 현재 폴더가 전송되며, 첫 실행 이후에는 바뀐 파일만 보냅니다. `.git`, `.hg`, `.svn`, `node_modules`, 가상 환경(`pyvenv.cfg` 파일이나 `conda-meta/` 디렉터리가 있는 폴더 포함), 캐시, 그리고 비밀 정보가 들어 있는 경우가 많은 파일(`.env`, `*.pem`, `*.key`, SSH 키, 클라우드·패키지 레지스트리·데이터베이스 로그인 정보)은 제외됩니다. [전체 목록](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#what-is-sent-to-the-worker)을 참고하세요. 그 외의 비밀 파일이나 키 파일은 `.runthereignore`에 적어 두지 않으면 업로드되며, 이름이 비밀 정보처럼 보이면 보내기 전에 경고합니다. `runthere run --dry-run`으로 무엇이 전송될지 미리 볼 수 있습니다.
- **돌아오는 파일:** 요청한 파일만 가져옵니다. 그사이에 직접 수정한 파일은 덮어쓰지 않습니다.
- **소프트웨어:** 작업은 워커에 설치된 프로그램을 사용하며, runthere는 아무것도 설치하지 않습니다. `node_modules`와 가상 환경은 전송되지 않으므로 프로젝트의 패키지는 작업에서 설치합니다. 예: `runthere run --workspace -- sh -c 'npm install && npm test'`. Python은 `runthere serve`를 실행하기 *전에* 환경을 활성화하거나, [Docker를 사용](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#run-jobs-in-docker)하세요.
- **Ctrl+C**를 누르면 작업이 취소되며, 워커에 닿지 않아 취소할 수 없으면 그 사실을 알려줍니다. 단순히 연결이 끊겼다고 작업이 취소되지는 않습니다.
- **워커를 계속 쓸 수 있게 유지:** 작업은 낮은 우선순위로 실행되고 출력량이 제한되며, 배터리로 동작 중인 노트북은 새 작업을 받지 않습니다(`serve --allow-battery`로 바꿀 수 있습니다). [시간, 디스크, 메모리, CPU도 제한](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#limits-on-jobs)할 수 있습니다.
- **마지막 결정은 여러분이 합니다:** `runthere serve --approve`로 시작하면, 여러분이 워커에서 `runthere worker approve`로 내용을 보고 동의할 때까지 작업이 기다립니다. [에이전트가 작업을 보낼 때](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#approving-jobs) 유용합니다.
- **IP 주소가 바뀌어도** 다시 페어링할 필요가 없습니다. `runthere find`가 인증서로 로컬 네트워크에서 워커를 찾고, `runthere address NAME new-ip`로 주소를 갱신합니다.
- **절전 상태의 워커**는 Wake-on-LAN이 설정되어 있으면 같은 네트워크의 컴퓨터에서 `runthere wake NAME --wait 60`으로 깨울 수 있습니다. [방법](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md#the-worker-is-asleep)은 시스템마다 다르며, Wi-Fi에서는 작동하지 않는 경우가 많습니다.

## 여러 컴퓨터

작업을 수행할 각 컴퓨터에서 `runthere serve`를 실행한 뒤, 클라이언트에서 이름을 붙여 각각 페어링하세요.

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

페어링 정보는 컴퓨터별로 저장되므로, 작업을 보내는 각 컴퓨터(예: 에이전트가 실행되는 각 컴퓨터)가 `--name`을 지정해 워커마다 직접 페어링해야 합니다. 페어링 코드는 한 번만 쓸 수 있으며, 워커에서 `runthere code`를 실행하면 새 코드를 받을 수 있습니다.

이제 `runthere check`를 실행하면 컴퓨터마다 한 줄씩 표시되어 고를 수 있습니다. (이 예시는 테스트 컴퓨터 한 대의 워커 두 개로 기록해 수치가 같습니다.)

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

`--host`를 생략하면 기본 워커를 사용합니다(`*` 표시; `runthere use desktop`으로 변경). runthere는 컴퓨터를 임의로 선택하지 않습니다. 한 컴퓨터가 워커이면서 동시에 클라이언트일 수도 있습니다.

## AI 에이전트에서 사용하기

1. 에이전트가 실행되는 모든 컴퓨터를 위 방법대로 각 워커와 직접 페어링하세요(`--name`으로 각 워커에 이름을 붙입니다). 에이전트가 페어링 코드나 토큰을 다루게 해서는 안 됩니다.
2. 에이전트가 실행되는 각 컴퓨터에 내장 지침("스킬")을 설치하세요.

```bash
runthere agent install
```

3. 예를 들어 아래 문구를 붙여 넣어 워커에서 작업을 실행하라고 요청하세요.

```text
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

스킬은 Claude Code, Codex, Cursor, Gemini CLI가 스킬을 찾는 위치에 설치되며, 다른 에이전트에서는 `runthere agent show`로 내용을 출력할 수 있습니다. 프로그램이 읽기 쉽게 `--json`은 결과와 다음에 실행할 명령어를 담은 단일 객체를 반환하고, `--max-wait`는 에이전트 자체 명령 시간제한보다 먼저 반환되도록 합니다. [에이전트 가이드](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md).

Claude Code에서는 같은 스킬을 플러그인으로 대신 추가할 수도 있습니다: `/plugin install runthere --marketplace ApoorvSaxena0109/runthere`. `runthere` 명령어는 따로 설치해야 합니다.

MCP를 지원하는 에이전트는 runthere를 도구로 사용할 수도 있습니다: `claude mcp add runthere -- runthere mcp` ([다른 클라이언트](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md#use-it-from-an-mcp-client)).

## 보안

- **토큰을 가진 사람은 워커에서 여러분의 사용자 계정으로 어떤 명령어든 실행할 수 있습니다.** 이는 SSH 로그인과 같은 권한입니다. 그런 권한을 줄 수 있는 사람과 에이전트에게만 토큰을 주세요.
- `runthere serve --docker IMAGE`로 워커를 시작하지 않는 한 **샌드박스가 없습니다.** 컨테이너도 완벽한 보장은 아닙니다.
- **신뢰하는 네트워크, VPN 또는 SSH 터널 안에서만 워커를 사용하세요.** 워커의 포트를 인터넷에 열지 마세요.
- **결과물은 다른 컴퓨터에서 온 코드입니다.** 작업이 바꾼 파일을 실행하기 전에 먼저 확인하세요.
- 워커에서 **접근 권한 회수하기:** `runthere tokens`로 토큰 목록을 보고 `runthere revoke <token-id>`로 회수할 수 있습니다. 페어링으로 부여된 권한은 30일 동안 사용하지 않거나, 늦어도 페어링 후 180일이 지나면 자동으로 만료됩니다(`serve --no-renew`를 쓰면 30일로 고정).
- 워커에서 **실행 중인 작업 확인 및 제어:** `runthere worker status`로 누가 접근 권한을 가졌고 무엇이 실행 중인지 보고, `runthere worker pause`로 새 작업을 보류하며, `cancel`로 작업을 멈추고 `log`로 기록을 확인합니다. `worker clean`은 디스크 공간을 비우고 `worker reset`은 모든 권한을 회수하고 작업 데이터를 모두 삭제합니다. 두 명령 모두 먼저 확인을 받습니다.
- **공유 중지하기:** `runthere serve`가 실행 중인 터미널에서 Ctrl+C를 누르거나 `runthere worker stop`을 실행하세요.
- **요청하지 않은 작업은 백그라운드에서 실행되지 않습니다.** `runthere service install`은 여러분의 확인을 받은 뒤 터미널 없이도 워커를 계속 실행하게 해주며, `runthere service remove`로 제거합니다.

[보호되는 것과 보호되지 않는 것](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md). 보안 취약점은 [SECURITY.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/SECURITY.md)의 안내에 따라 제보해 주세요.

## 문서

| 페이지 | 다루는 내용 |
|---|---|
| [시작하기](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md) | 설치, 페어링, 결과 가져오기, 긴 작업, Docker, 터널, 제거 |
| [문제 해결](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md) | 오류 메시지와 대처 방법 |
| [명령어 레퍼런스](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md) | 모든 명령어, 옵션, 종료 코드, 환경 변수 |
| [AI 에이전트](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md) | 에이전트 설정과 권한 제한 방법 |
| [보안 모델](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md) | 보호 범위, 한계, 각 파일이 저장되는 위치 |
| [예제](https://github.com/ApoorvSaxena0109/runthere/tree/main/examples) | 직접 실행할 수 있는 스크립트: 노트북에서 테스트 실행, 긴 작업, 네트워크 없는 컨테이너에서 에이전트 코드 실행 |

왜 그냥 SSH를 쓰지 않는지 궁금하신가요? [runthere가 더해주는 것](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#why-not-just-ssh).

## 기여 및 라이선스

버그 제보와 수정은 언제든 환영합니다. [CONTRIBUTING.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CONTRIBUTING.md)와 [행동 강령](https://github.com/ApoorvSaxena0109/runthere/blob/main/CODE_OF_CONDUCT.md)을 참고해 주세요. 변경 사항은 [CHANGELOG.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CHANGELOG.md)에 정리되어 있습니다. runthere가 시간을 아껴 주었다면, GitHub에서 별을 눌러 주세요. 다른 사람들이 찾는 데 도움이 됩니다.

[![기여자](https://contrib.rocks/image?repo=ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/graphs/contributors)

runthere는 [Apache License 2.0](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)으로 배포됩니다. 유일한 직접 의존성은 [cryptography](https://github.com/pyca/cryptography)이며 패키지 관리자가 함께 설치합니다.
