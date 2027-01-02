<!-- i18n-source: README.md sha256:c117e712273d1b28 -->
<!-- i18n-languages:start -->
[English](https://github.com/ApoorvSaxena0109/runthere/blob/main/README.md) · [繁體中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-TW.md) · [简体中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-CN.md) · [日本語](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ja.md) · [Español](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.es.md) · [한국어](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ko.md) · Português (Brasil)
<!-- i18n-languages:end -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-dark.svg">
  <img alt="runthere" src="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-light.svg" width="320">
</picture>

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![Versão publicada](https://img.shields.io/github/v/release/ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/runthere?cacheSeconds=3600)](https://pypi.org/project/runthere/)
[![Licença: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/pyproject.toml)
[![Plataformas: Linux, macOS, cliente Windows](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20client-blue.svg)](https://github.com/ApoorvSaxena0109/runthere#readme)

> Esta é uma tradução. O README em inglês é a versão de referência.

### Dê ao seu agente de programação um segundo computador

O runthere é uma ferramenta de linha de comando que permite que **seu agente de programação execute builds, testes e treinamentos em outro computador seu.** Pareie os dois uma vez com um código curto. Não há conta, nem nuvem, nem servidor SSH: os computadores conversam diretamente por TLS, e o worker é reconhecido pelo certificado fixado.

```bash
# on both computers
uv tool install runthere

# on the other computer: shows a pairing code
runthere serve

# on this one: type the code once
runthere pair --ip ADDRESS
```

Depois execute o que quiser lá e traga os resultados de volta:

```bash
runthere run -o model/ -- python3 train.py
```

Seu agente também pode usá-lo. Peça:

> Treine isto no meu desktop e traga o modelo de volta.

Ele verifica o que o outro computador tem, envia o projeto, espera o job terminar e traz os resultados de volta. O Claude Code, o Codex, o Cursor e o Gemini CLI aprendem os comandos com uma skill que o `runthere agent install` grava. No outro computador, você pode acompanhar os jobs dele, pará-los ou cortar o acesso a qualquer momento.

**O que ele não é:** uma sandbox. Sem `--docker`, um job pode fazer no worker tudo o que o seu usuário pode fazer.

**Por que não `ssh` e `rsync`?** Com eles, você ou seu agente precisa escrever a lista de exclusões, manter o job vivo se a conexão cair e descobrir o que copiar de volta. O `runthere run` já deixa de fora os arquivos de segredo comuns, coloca o job na fila e o mantém rodando sem a conexão, e não sobrescreve arquivos que você editou nesse meio-tempo. O worker não precisa de servidor SSH.

> **Status:** versão 0.1.6; os comandos ainda podem mudar. Roda em Linux e macOS, com um cliente Windows.

Só tem um computador? Dá para experimentar nele mesmo em um minuto: veja o [início rápido](#início-rápido).

![Dois terminais: o runthere serve no desktop mostra um código de pareamento; no notebook, o runthere pair recebe o código e o runthere run executa os testes no desktop e traz o relatório de volta.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo.svg)

*Saída real, gravada entre dois contêineres chamados laptop e desktop em um mesmo computador. As linhas são encurtadas com "..."; a digitação e as pausas têm ritmo pensado para leitura.*

![Um computador Linux e um MacBook: os testes passam no computador Linux, o runthere check compara os dois pelo Tailscale, e o runthere run envia o projeto, executa os mesmos testes no MacBook e traz o test-report.txt de volta.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo-tailscale.svg)

*Uma execução real entre dois computadores diferentes, um desktop Linux e um MacBook, pelo Tailscale. O endereço do Tailscale está oculto e a etapa de pareamento não aparece; nada mais foi editado, exceto as pausas entre as etapas, que foram encurtadas.*

## Índice

- [Instalar](#instalar)
- [Início rápido](#início-rápido)
- [Uso no dia a dia](#uso-no-dia-a-dia)
- [Várias máquinas](#várias-máquinas)
- [Use a partir de um agente de IA](#use-a-partir-de-um-agente-de-ia)
- [Segurança](#segurança)
- [Documentação](#documentação)
- [Contribuindo e licença](#contribuindo-e-licença)

## Instalar

Instale nas **duas** máquinas. Você precisa do Python 3.9 ou mais novo. O worker precisa de Linux ou macOS; o cliente também pode ser [Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows). Use o [uv](https://docs.astral.sh/uv/):

```bash
uv tool install runthere
```

ou o [pipx](https://pipx.pypa.io/):

```bash
pipx install runthere
```

ou o [Homebrew](https://brew.sh/):

```bash
brew install ApoorvSaxena0109/tap/runthere
```

Confira com `runthere --version`. Se o comando não for encontrado, execute `uv tool update-shell` ou `pipx ensurepath` e abra um novo terminal. Essas formas instalam a versão mais recente, do [PyPI](https://pypi.org/project/runthere/) ou pelo tap do Homebrew. Cada versão também tem um wheel e seus checksums na [página de releases](https://github.com/ApoorvSaxena0109/runthere/releases). [Outras formas de instalar](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#install).

## Início rápido

O **worker** é a máquina que faz o trabalho. O **cliente** é a máquina em que você digita. O cliente precisa conseguir alcançar o worker: na mesma rede, ou por uma VPN. (Se não conseguir, mas você conseguir acessar por SSH do worker para o cliente, use o [túnel SSH](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#when-the-client-cannot-reach-the-worker).)

Com um só computador, dá para experimentar nele mesmo: no passo 1, execute `runthere serve --bind 127.0.0.1`; no passo 2 (em um segundo terminal), `runthere pair --ip 127.0.0.1 --name trial`. O nome que o passo 3 mostra é, então, o deste mesmo computador. Depois, `runthere forget trial` apaga o worker salvo e mostra como revogar o token dele.

### 1. No worker: comece a compartilhar

```bash
runthere serve
```

Ele mostra o endereço e um código de pareamento de uso único:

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

Deixe-o rodando, ou depois [configure-o uma vez como serviço em segundo plano](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#keep-the-worker-running).

### 2. No cliente: pareie

Use o endereço que o seu worker mostrou e digite o código quando for pedido:

```bash
runthere pair --ip 192.168.1.42
```

Ele responde `Paired.` e diz até quando o acesso dura. O token é salvo para você e não é exibido; `runthere token` o mostra quando você precisar dele em outro lugar, e ele deve ser tratado como uma senha.

Se você já tem acesso SSH ao worker, o `runthere setup user@host` no cliente faz os passos 1 e 2 depois de mostrar o que vai fazer e perguntar. É [experimental](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#both-ends-at-once-over-ssh-experimental).

### 3. No cliente: execute seu primeiro job

```bash
mkdir -p ~/runthere-test && cd ~/runthere-test
runthere run -- uname -n
```

O nome que ele mostra é o do worker, não o desta máquina. Agora envie um arquivo, execute-o lá e busque o que ele escreveu:

```bash
echo 'print("made on the worker", file=open("result.txt", "w"))' > job.py
runthere run -o result.txt -- python3 job.py
cat result.txt
```

No PowerShell ou no Prompt de Comando do Windows, algumas dessas linhas não funcionam como estão escritas: use [as linhas para Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows).

## Uso no dia a dia

Execute estes comandos no cliente, dentro da pasta do seu projeto.

| Para fazer isto | Digite |
|---|---|
| Executar um comando e buscar um arquivo ou pasta | `runthere run -o dist/ -- make release` |
| Buscar tudo o que o job adicionou ou alterou | `runthere run --changed -- make` |
| Usar sintaxe de shell, como `&&` ou pipes | `runthere run -- sh -c 'make && make test'` |
| Compilar de novo a partir de onde a última execução parou | `runthere run --workspace --tail 30 -- make` |
| Iniciar um job longo e sair | `runthere run --detach -- python3 train.py` |
| Voltar para buscá-lo (ele mostra o ID do job) | `runthere wait <job-id> -o checkpoints/` |
| Comparar esta máquina com o worker | `runthere check` |
| Ver seus jobs | `runthere jobs` |

- **O que é enviado:** a pasta atual; depois da primeira vez, só o que mudou. `.git`, `.hg`, `.svn`, `node_modules`, ambientes virtuais (incluindo pastas que contêm `pyvenv.cfg` ou um diretório `conda-meta/`), caches e arquivos que costumam guardar segredos (`.env`, `*.pem`, `*.key`, chaves SSH e credenciais de nuvem, de registros de pacotes e de bancos de dados) ficam de fora: veja [a lista completa](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#what-is-sent-to-the-worker). Qualquer outro arquivo de segredo ou chave é enviado, com um aviso antes se o nome parecer o de um segredo, a menos que esteja listado em um arquivo `.runthereignore`. `runthere run --dry-run` mostra o que seria enviado.
- **O que volta:** só o que você pedir. Um arquivo que você mesmo alterou nesse meio-tempo não é sobrescrito.
- **Software:** os jobs usam o que está instalado no worker, e o runthere não instala nada. `node_modules` e ambientes virtuais não são enviados, então o próprio job instala os pacotes do projeto, p. ex. `runthere run --workspace -- sh -c 'npm install && npm test'`. Para Python, ative um ambiente *antes* do `runthere serve`, ou [use Docker](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#run-jobs-in-docker).
- **Ctrl+C** cancela o job, e avisa se não conseguir alcançar o worker para fazer isso. Uma conexão perdida não cancela.
- **Seu worker continua utilizável:** os jobs rodam com prioridade baixa, a saída deles tem um limite, e um notebook na bateria não aceita jobs novos (`serve --allow-battery` muda isso). Você também pode [limitar tempo, disco, memória e CPUs](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#limits-on-jobs).
- **A última palavra pode ser sua:** com `runthere serve --approve`, cada job espera até você olhar e concordar, com `runthere worker approve` no worker. É útil quando [um agente envia os jobs](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#approving-jobs).
- **Um endereço IP novo** não precisa de um novo pareamento: `runthere find` procura o worker na rede local pelo certificado dele, e `runthere address NAME new-ip` o define.
- **Um worker suspenso** pode ser acordado com `runthere wake NAME --wait 60`, a partir de um computador na mesma rede, se estiver configurado para Wake-on-LAN. [As etapas](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md#the-worker-is-asleep) dependem do sistema, e muitas vezes não funciona por Wi-Fi.

## Várias máquinas

Execute `runthere serve` em cada máquina que deve fazer trabalho, depois pareie cada uma a partir do cliente e dê um nome a ela:

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

Os pareamentos são salvos por computador, então cada computador que envia trabalho, como cada um em que um agente roda, pareia ele mesmo com cada worker, com `--name` para cada um. Um código funciona uma vez: `runthere code` no worker gera um novo.

O `runthere check` agora mostra uma linha para cada um, para você escolher. (Este exemplo vem de dois workers em um mesmo computador de teste, por isso os números coincidem.)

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

Sem `--host`, o padrão é usado (marcado com `*`; mude com `runthere use desktop`). O runthere nunca escolhe uma máquina por você. Uma máquina pode ser worker e cliente ao mesmo tempo.

## Use a partir de um agente de IA

1. Pareie você mesmo cada computador em que um agente roda com cada worker, como acima (`--name` dá nome a cada worker). Um agente não deve lidar com códigos ou tokens.
2. Em cada computador em que um agente roda, instale as instruções incluídas (uma "skill"):

```bash
runthere agent install
```

3. Peça para ele executar algo em um worker, por exemplo colando isto:

```text
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

A skill vai para onde o Claude Code, o Codex, o Cursor e o Gemini CLI procuram skills; `runthere agent show` a mostra para qualquer outro agente. Para programas, `--json` fornece um objeto com o resultado e o próximo comando a executar, e `--max-wait` retorna antes do timeout de comando do próprio agente. [Guia para agentes](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md).

No Claude Code, você também pode adicionar a mesma skill como plugin: `/plugin install runthere --marketplace ApoorvSaxena0109/runthere`. O comando `runthere` continua sendo instalado à parte.

Um agente com suporte a MCP pode usar o runthere como ferramentas: `claude mcp add runthere -- runthere mcp` ([outros clientes](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md#use-it-from-an-mcp-client)).

## Segurança

- **Um token permite ao seu detentor executar qualquer comando no worker, como o seu usuário.** É o mesmo poder de um login SSH. Dê um token só a pessoas e agentes a quem você daria isso.
- **Não há sandbox**, a menos que você inicie o worker com `runthere serve --docker IMAGE`, e um contêiner também não é garantia.
- **Mantenha o worker em uma rede em que você confia,** uma VPN ou um túnel SSH. Não abra a porta dele para a internet.
- **Resultados são código vindo de outra máquina.** Olhe antes de executar o que um job alterou.
- **Retire o acesso** no worker: `runthere tokens` lista os tokens, `runthere revoke <token-id>` revoga um deles. O acesso do pareamento também termina sozinho: depois de 30 dias sem uso, e no máximo 180 dias depois do pareamento (`serve --no-renew` para 30 dias fixos).
- **Veja e controle o que roda** no worker: `runthere worker status` mostra quem tem acesso e o que está rodando, `runthere worker pause` segura trabalhos novos, `cancel` para um job e `log` mostra o que aconteceu. `worker clean` libera espaço em disco e `worker reset` revoga todo mundo e apaga todos os dados de jobs; os dois perguntam antes.
- **Pare de compartilhar** com Ctrl+C no terminal que roda o `runthere serve`, ou com `runthere worker stop`.
- **Nada roda em segundo plano a menos que você peça.** `runthere service install` mantém um worker rodando sem terminal, depois de um sim seu; `runthere service remove` o retira.

[O que é protegido e o que não é](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md). Relate vulnerabilidades como descrito em [SECURITY.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/SECURITY.md).

## Documentação

| Página | O que ela cobre |
|---|---|
| [Primeiros passos](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md) | Instalação, pareamento, resultados, jobs longos, Docker, túneis, desinstalação |
| [Solução de problemas](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md) | Mensagens de erro e o que fazer com elas |
| [Referência de comandos](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md) | Cada comando, opção, código de saída e variável de ambiente |
| [Agentes de IA](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md) | Configurar um agente e limitar o que ele pode fazer |
| [Modelo de segurança](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md) | Proteções, limites e o que é armazenado onde |
| [Exemplos](https://github.com/ApoorvSaxena0109/runthere/tree/main/examples) | Scripts para executar: testes a partir de um notebook, um job longo, código de agente em um contêiner sem rede |

Quer saber por que não usar só SSH? [O que o runthere adiciona](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#why-not-just-ssh).

## Contribuindo e licença

Relatos de bugs e correções são bem-vindos: veja [CONTRIBUTING.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CONTRIBUTING.md) e o [Código de Conduta](https://github.com/ApoorvSaxena0109/runthere/blob/main/CODE_OF_CONDUCT.md). As mudanças estão listadas em [CHANGELOG.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CHANGELOG.md). Se o runthere economiza o seu tempo, uma estrela no GitHub ajuda outras pessoas a encontrá-lo.

[![Contribuidores](https://contrib.rocks/image?repo=ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/graphs/contributors)

O runthere é publicado sob a [Licença Apache 2.0](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE). Sua única dependência direta é a [cryptography](https://github.com/pyca/cryptography), que o seu gerenciador de pacotes instala.
