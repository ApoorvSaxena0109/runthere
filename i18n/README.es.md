<!-- i18n-source: README.md sha256:c117e712273d1b28 -->
<!-- i18n-languages:start -->
[English](https://github.com/ApoorvSaxena0109/runthere/blob/main/README.md) · [繁體中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-TW.md) · [简体中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-CN.md) · [日本語](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ja.md) · Español · [한국어](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ko.md) · [Português (Brasil)](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.pt-BR.md)
<!-- i18n-languages:end -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-dark.svg">
  <img alt="runthere" src="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-light.svg" width="320">
</picture>

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![Versión publicada](https://img.shields.io/github/v/release/ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/runthere?cacheSeconds=3600)](https://pypi.org/project/runthere/)
[![Licencia: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/pyproject.toml)
[![Plataformas: Linux, macOS, cliente de Windows](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20client-blue.svg)](https://github.com/ApoorvSaxena0109/runthere#readme)

> Esta es una traducción. El README en inglés es la versión de referencia.

### Dale a tu agente de programación un segundo ordenador

runthere es una herramienta de línea de comandos que permite que **tu agente de programación ejecute compilaciones, tests y entrenamientos en otro ordenador tuyo.** Empareja los dos una vez con un código corto. No hay cuenta, ni nube, ni servidor SSH: los ordenadores se comunican directamente por TLS, y el worker se reconoce por su certificado fijado.

```bash
# on both computers
uv tool install runthere

# on the other computer: shows a pairing code
runthere serve

# on this one: type the code once
runthere pair --ip ADDRESS
```

Después ejecuta allí lo que quieras y trae los resultados:

```bash
runthere run -o model/ -- python3 train.py
```

Tu agente también puede usarlo. Pídele:

> Entrena esto en mi ordenador de sobremesa y tráeme el modelo.

Comprueba qué tiene el otro ordenador, envía el proyecto, espera a que termine el trabajo y trae los resultados. Claude Code, Codex, Cursor y Gemini CLI aprenden los comandos de una skill que escribe `runthere agent install`. En el otro ordenador puedes ver sus trabajos, detenerlos o cortarle el acceso en cualquier momento.

**Lo que no es:** un entorno aislado. Sin `--docker`, un trabajo puede hacer en el worker todo lo que puede hacer tu usuario.

**¿Por qué no `ssh` y `rsync`?** Con ellos, tú o tu agente tenéis que escribir la lista de exclusiones, mantener vivo el trabajo si se corta la conexión y decidir qué copiar de vuelta. `runthere run` excluye de serie los archivos de secretos habituales, pone el trabajo en cola y lo mantiene en marcha sin la conexión, y no sobrescribe los archivos que hayas editado mientras tanto. El worker no necesita un servidor SSH.

> **Estado:** versión 0.1.6; los comandos todavía pueden cambiar. Funciona en Linux y macOS, y tiene un cliente para Windows.

¿Solo tienes un ordenador? Puedes probarlo en él mismo en un minuto: consulta el [inicio rápido](#inicio-rápido).

![Dos terminales: runthere serve en el equipo de sobremesa muestra un código de emparejamiento; en el portátil, runthere pair lo recibe y runthere run ejecuta los tests en el sobremesa y trae de vuelta el informe.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo.svg)

*Salida real, grabada entre dos contenedores llamados laptop y desktop en un mismo ordenador. Las líneas se acortan con "..."; el ritmo de escritura y las pausas está ajustado para facilitar la lectura.*

![Un ordenador Linux y un MacBook: los tests pasan en el ordenador Linux, runthere check compara los dos a través de Tailscale, y runthere run envía el proyecto, ejecuta los mismos tests en el MacBook y trae de vuelta test-report.txt.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo-tailscale.svg)

*Una ejecución real entre dos ordenadores distintos, un equipo de sobremesa Linux y un MacBook, a través de Tailscale. La dirección de Tailscale está oculta y no se muestra el emparejamiento; no se ha editado nada más, salvo las pausas entre pasos, que se han acortado.*

## Contenido

- [Instalación](#instalación)
- [Inicio rápido](#inicio-rápido)
- [Uso diario](#uso-diario)
- [Varias máquinas](#varias-máquinas)
- [Usarlo desde un agente de IA](#usarlo-desde-un-agente-de-ia)
- [Seguridad](#seguridad)
- [Documentación](#documentación)
- [Contribuir y licencia](#contribuir-y-licencia)

## Instalación

Instálalo en **ambas** máquinas. Necesitas Python 3.9 o posterior. El worker necesita Linux o macOS; el cliente también puede ser [Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows). Usa [uv](https://docs.astral.sh/uv/):

```bash
uv tool install runthere
```

o [pipx](https://pipx.pypa.io/):

```bash
pipx install runthere
```

o [Homebrew](https://brew.sh/):

```bash
brew install ApoorvSaxena0109/tap/runthere
```

Compruébalo con `runthere --version`. Si no se encuentra el comando, ejecuta `uv tool update-shell` o `pipx ensurepath` y abre una terminal nueva. Estos comandos instalan la última versión publicada, desde [PyPI](https://pypi.org/project/runthere/) o mediante el tap de Homebrew. Cada versión tiene además un wheel y sus sumas de verificación en la [página de releases](https://github.com/ApoorvSaxena0109/runthere/releases). [Otras formas de instalarlo](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#install).

## Inicio rápido

El **worker** es la máquina que hace el trabajo. El **cliente** es la máquina en la que escribes. El cliente tiene que poder llegar al worker: la misma red, o una VPN. (Si no puede, pero tú puedes conectarte por SSH desde el worker al cliente, usa el [túnel SSH](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#when-the-client-cannot-reach-the-worker).)

Con un solo ordenador, puedes probarlo en él mismo: en el paso 1 ejecuta `runthere serve --bind 127.0.0.1`, y en el paso 2 (en una segunda terminal) `runthere pair --ip 127.0.0.1 --name trial`. El nombre que imprime el paso 3 es entonces el de este mismo ordenador. Después, `runthere forget trial` borra el worker guardado e imprime cómo revocar su token.

### 1. En el worker: empieza a compartir

```bash
runthere serve
```

Muestra su dirección y un código de emparejamiento de un solo uso:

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

Déjalo en marcha, o más adelante [configúralo una vez como servicio en segundo plano](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#keep-the-worker-running).

### 2. En el cliente: empareja

Usa la dirección que mostró tu worker y escribe el código cuando se te pida:

```bash
runthere pair --ip 192.168.1.42
```

Responde `Paired.` e indica hasta cuándo dura el acceso. El token se guarda automáticamente y no se muestra; `runthere token` lo imprime cuando lo necesites en otro sitio, y debes tratarlo como una contraseña.

Si ya tienes acceso SSH al worker, `runthere setup user@host` en el cliente hace los pasos 1 y 2 después de mostrar lo que va a hacer y preguntarte. Es [experimental](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#both-ends-at-once-over-ssh-experimental).

### 3. En el cliente: ejecuta tu primer trabajo

```bash
mkdir -p ~/runthere-test && cd ~/runthere-test
runthere run -- uname -n
```

El nombre que imprime es el del worker, no el de esta máquina. Ahora envía un archivo, ejecútalo allí y trae lo que escribió:

```bash
echo 'print("made on the worker", file=open("result.txt", "w"))' > job.py
runthere run -o result.txt -- python3 job.py
cat result.txt
```

En Windows PowerShell o en el Símbolo del sistema, algunas de estas líneas no funcionan tal como están escritas: usa [las de Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows).

## Uso diario

Ejecuta estos comandos en el cliente, dentro de la carpeta de tu proyecto.

| Para hacer esto | Escribe |
|---|---|
| Ejecutar un comando y traer un archivo o carpeta | `runthere run -o dist/ -- make release` |
| Traer todo lo que el trabajo añadió o cambió | `runthere run --changed -- make` |
| Usar sintaxis de shell como `&&` o tuberías | `runthere run -- sh -c 'make && make test'` |
| Volver a compilar desde donde quedó la última ejecución | `runthere run --workspace --tail 30 -- make` |
| Iniciar un trabajo largo y marcharte | `runthere run --detach -- python3 train.py` |
| Volver más tarde a por él (su ID se muestra al iniciarlo) | `runthere wait <job-id> -o checkpoints/` |
| Comparar esta máquina con el worker | `runthere check` |
| Ver tus trabajos | `runthere jobs` |

- **Qué se envía:** la carpeta actual; después de la primera vez, solo lo que cambió. Se excluyen `.git`, `.hg`, `.svn`, `node_modules`, los entornos virtuales (incluidas las carpetas que contienen `pyvenv.cfg` o un directorio `conda-meta/`), las cachés y los archivos que suelen contener secretos (`.env`, `*.pem`, `*.key`, claves SSH y credenciales de nubes, registros de paquetes y bases de datos): consulta [la lista completa](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#what-is-sent-to-the-worker). Cualquier otro archivo secreto o de claves se sube, con un aviso previo si su nombre parece el de un secreto, salvo que figure en un archivo `.runthereignore`. `runthere run --dry-run` muestra lo que se enviaría.
- **Qué vuelve:** solo lo que pidas. Un archivo que hayas cambiado tú mientras tanto no se sobrescribe.
- **Software:** los trabajos usan lo que está instalado en el worker, y runthere no instala nada. `node_modules` y los entornos virtuales no se envían, así que el propio trabajo instala los paquetes del proyecto, p. ej. `runthere run --workspace -- sh -c 'npm install && npm test'`. Con Python, activa un entorno *antes* de `runthere serve`, o [usa Docker](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#run-jobs-in-docker).
- **Ctrl+C** cancela el trabajo, y te avisa si no se puede contactar con el worker para hacerlo. Perder la conexión no lo cancela.
- **Tu worker sigue siendo utilizable:** los trabajos se ejecutan con prioridad baja, su salida tiene un tope y un portátil con batería no acepta trabajos nuevos (`serve --allow-battery` cambia eso). También puedes [limitar el tiempo, el disco, la memoria y las CPU](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#limits-on-jobs).
- **Puedes tener la última palabra:** con `runthere serve --approve`, cada trabajo espera hasta que lo revises y lo aceptes, con `runthere worker approve` en el worker. Es útil cuando [los trabajos los envía un agente](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#approving-jobs).
- **Una dirección IP nueva** no requiere volver a emparejar: `runthere find` busca el worker en la red local por su certificado, y `runthere address NAME new-ip` la establece.
- **Un worker en suspensión** se puede despertar con `runthere wake NAME --wait 60`, desde un ordenador de su misma red, si está configurado para Wake-on-LAN. [Los pasos](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md#the-worker-is-asleep) dependen del sistema, y a menudo no funciona por Wi-Fi.

## Varias máquinas

Ejecuta `runthere serve` en cada máquina que deba hacer trabajo, luego empareja cada una desde el cliente y dale un nombre:

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

Los emparejamientos se guardan en cada equipo, así que cada equipo que envíe trabajo, como cada uno donde se ejecute un agente, se empareja él mismo con cada worker, usando `--name` para cada uno. Un código sirve una sola vez: `runthere code` en el worker genera otro.

Ahora `runthere check` muestra una línea por cada una, para que puedas elegir. (Este ejemplo procede de dos workers en un mismo equipo de pruebas, por eso las cifras coinciden.)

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

Sin `--host`, se usa la predeterminada (marcada con `*`; cámbiala con `runthere use desktop`). runthere nunca elige una máquina por ti. Una máquina puede ser worker y cliente a la vez.

## Usarlo desde un agente de IA

1. Empareja tú cada equipo donde se ejecute un agente con cada worker, como se indica arriba (`--name` da nombre a cada worker). Un agente no debería manejar códigos ni tokens.
2. En cada equipo donde se ejecute un agente, instala las instrucciones incluidas (una "skill"):

```bash
runthere agent install
```

3. Pídele que ejecute algo en un worker, por ejemplo pegando esto:

```text
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

La skill se instala donde Claude Code, Codex, Cursor y Gemini CLI buscan las skills; `runthere agent show` la imprime para cualquier otro agente. Para programas, `--json` devuelve un objeto con el resultado y el siguiente comando que ejecutar, y `--max-wait` retorna antes de que venza el tiempo límite de comandos del propio agente. [Guía para agentes](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md).

En Claude Code también puedes añadir la misma skill como plugin: `/plugin install runthere --marketplace ApoorvSaxena0109/runthere`. El comando `runthere` se instala aparte.

Un agente compatible con MCP puede usar runthere como herramientas: `claude mcp add runthere -- runthere mcp` ([otros clientes](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md#use-it-from-an-mcp-client)).

## Seguridad

- **Un token permite a quien lo tenga ejecutar cualquier comando en el worker, como tu usuario.** Es el mismo poder que un inicio de sesión por SSH. Dáselo solo a las personas y agentes a quienes darías ese mismo poder.
- **No hay sandbox** a menos que inicies el worker con `runthere serve --docker IMAGE`, y un contenedor tampoco es una garantía.
- **Mantén el worker en una red de confianza,** una VPN o un túnel SSH. No abras su puerto a internet.
- **Los resultados son código de otra máquina.** Revisa lo que un trabajo cambió antes de ejecutarlo.
- **Retira el acceso** en el worker: `runthere tokens` lista los tokens y `runthere revoke <token-id>` anula uno. El acceso obtenido por emparejamiento también termina solo: tras 30 días sin uso, y como máximo 180 días después del emparejamiento (`serve --no-renew` para 30 días fijos).
- **Mira y controla lo que se ejecuta** en el worker: `runthere worker status` muestra quién tiene acceso y qué se está ejecutando, `runthere worker pause` retiene el trabajo nuevo, `cancel` detiene un trabajo y `log` muestra lo que ha pasado. `worker clean` libera espacio en disco y `worker reset` revoca a todos y borra todos los datos de los trabajos; ambos preguntan antes.
- **Deja de compartir** con Ctrl+C en la terminal que ejecuta `runthere serve`, o con `runthere worker stop`.
- **Nada se ejecuta en segundo plano a menos que lo pidas.** `runthere service install` mantiene un worker en marcha sin terminal, después de que digas que sí; `runthere service remove` lo quita.

[Qué está protegido y qué no](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md). Informa de vulnerabilidades como se describe en [SECURITY.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/SECURITY.md).

## Documentación

| Página | Qué cubre |
|---|---|
| [Primeros pasos](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md) | Instalación, emparejamiento, resultados, trabajos largos, Docker, túneles, desinstalación |
| [Solución de problemas](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md) | Mensajes de error y qué hacer con ellos |
| [Referencia de comandos](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md) | Cada comando, opción, código de salida y variable de entorno |
| [Agentes de IA](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md) | Configurar un agente y limitar lo que puede hacer |
| [Modelo de seguridad](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md) | Protecciones, límites y qué se guarda dónde |
| [Ejemplos](https://github.com/ApoorvSaxena0109/runthere/tree/main/examples) | Scripts para ejecutar: tests desde un portátil, un trabajo largo, código de un agente en un contenedor sin red |

¿Te preguntas por qué no usar solo SSH? [Qué añade runthere](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#why-not-just-ssh).

## Contribuir y licencia

Los informes de errores y las correcciones son bienvenidos: consulta [CONTRIBUTING.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CONTRIBUTING.md) y el [Código de conducta](https://github.com/ApoorvSaxena0109/runthere/blob/main/CODE_OF_CONDUCT.md). Los cambios se registran en [CHANGELOG.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CHANGELOG.md). Si runthere te ahorra tiempo, una estrella en GitHub ayuda a que otras personas lo encuentren.

[![Contributors](https://contrib.rocks/image?repo=ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/graphs/contributors)

runthere se publica bajo la [licencia Apache 2.0](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE). Su única dependencia directa es [cryptography](https://github.com/pyca/cryptography), que instala tu gestor de paquetes.
