# 配置参考

> [!TIP]
> 配置文件较长，建议先阅读[快速开始](./quickstart.md)，再将本页作为配置参考。

配置文件支持热重载和自动补全。新版本增加配置项时，插件会自动为旧配置补充默认值。

```yaml
"!!mirror":
  root_path: # 镜像服目录
  is_mcdr: # 镜像服是否由 MCDR 运行
  mcsm: # MCSManager 配置
  terminal: # 通过命令行启动镜像服终端的配置
  sync: # 存档同步配置
  command:
    permission: # 指令权限配置
    action: # 指令行为配置
  display: # 显示配置
```

`sync` 和同步前备份的配置较多，分别见[文件同步](./sync.md)和[同步前备份](./backup.md)。

## 格式错误

配置文件不是有效的 YAML 时，插件不会修改它，并在控制台输出文件路径、出错的行列号和原因：

- 插件加载时出错，不会注册任何指令。修复后执行 `!!MCDR plugin reload mirror_mcsmcdr` 重新加载插件；
- 执行 `!!mirror reload` 时出错，插件继续使用原来的配置。修复后再次执行即可。

## 未知项

插件加载配置时，会从配置文件中删除它不认识的项（包括已删除的项和拼错的项），并在控制台逐项列出路径和值，同时在游戏内提示一次。删除前，原配置文件会备份为同目录下的 `config.yml.<时间>-<内容哈希>.bak`。

## 镜像服条目与继承

第一个镜像服条目是基础配置。后续镜像服条目会自动继承它的值，只需填写需要覆盖的配置。

**示例**

通过 `!!mirror2` 控制镜像服 2，并设置 `!!mirror2` 的实例 id 为 `abc123`，将 `!!mirror2` 的服务端名称改为 `Mirror2`：

```yaml
"!!mirror":
  # ...
"!!mirror2":
  mcsm:
    uuid: abc123
  display:
    server_name: Mirror2
```

你也可以借助 YAML 的特性来简化配置，例如：

```yaml
"!!mirror":
  # ...
"!!mirror2":
  mcsm.uuid: abc123
  display.server_name: Mirror2
```

`!!mirror2` 中未设置的参数会自动从第一个 `!!mirror` 中继承。例如 `!!mirror2` 中并未设置 `mcsm` 的 `url`，那么它继承 `!!mirror` 中 `mcsm` 的 `url`，即 `"http://127.0.0.1:23333/"`。

完整的示例见[多镜像服配置文件示例](#多镜像服配置文件示例)。

## root_path 与 is_mcdr

```yaml
root_path: "./Mirror"
is_mcdr: true
```

**root_path** `str`
- 镜像服所在的目录，相对于本服务端的 MCDR 根目录的相对路径或直接使用绝对路径，不能为空。
  - terminal 代理在此目录下执行 `launch_command`，`!!mirror recover` 在此目录中查找镜像服；
  - `is_mcdr` 为 `true` 时，该目录即为镜像服 MCDR 的目录（也是其 MCDR `config.yml` 所在目录）。`sync.target` 留空时，同步目标自动设置为此目录下镜像服 MCDR 的 `working_directory`；同步前备份在此目录的插件目录中查找镜像服的 PrimeBackup；
    - 推导同步目标和查找 PrimeBackup 时，插件只读取此目录下的 `config.yml`。如果镜像服 MCDR 是用其他配置文件启动的（例如 `launch_command` 为 `python -m mcdreforged start --config custom.yml`），请填写 `sync.target`，这种情况下不支持同步前备份；
  - `is_mcdr` 为 `false` 时，该目录即为服务端自己的目录。`sync.target` 留空时，同步目标就是它本身。

**is_mcdr** `bool`
- 镜像服是否由 MCDReforged 运行，默认为 `true`，普通服务端请设为 `false`。设为 `false` 时，不支持[同步前备份](./backup.md)，插件也不会在加载时自动接管未跟踪的服务端。
- 它还决定 `stop` 和 `kill` 向镜像服发送的指令：为 `true` 时，`stop` 发送 `!!MCDR server stop_exit`；为 `false` 时，`stop` 发送 Minecraft 的 `stop` 命令。

## mcsm：MCSManager 配置

此配置部分若有疑问，请参见 [MCSManager 官方文档](https://docs.mcsmanager.com/#/zh-cn/apis/readme)。

```yaml
mcsm:
  enable: false
  url: "http://127.0.0.1:23333/"
  uuid: 
  remote_uuid: 
  apikey: 
```

启用 MCSM 后，`terminal` 配置不再生效。

**enable** `bool`
- 是否启用 MCSM，你需要在配置完成此部分后将此选项设置为 `true`。

**url** `str`
- MCSManager 面板的访问地址，即请求 API 的地址。

**uuid** `str`
- 服务端实例的 id，即实例显示的 UID。

**remote_uuid** `str`
- 远程节点的 id，即实例显示的 GID。

**apikey** `str`
- 调用 API 接口必需的密钥，通常在用户界面可以查看。

## terminal：通过命令行启动镜像服终端的配置

```yaml
terminal:
  enable: false
  launch_command: "python -m mcdreforged"
  port: 
  terminal_name: "Mirror"
  proxy_type: 
  console_log: false
  auto_recover: true
  java_name: '^javaw?\d*(\.exe)?$'
```

`proxy_type` 为 `linux` 时，插件会创建一个新的 screen；为 `windows` 时，会创建一个新的命令行终端；为 `subprocess` 时，会在 MCDR 进程内启动镜像服子进程。镜像服停止后，Linux/Windows 代理创建的 screen/终端会自动关闭。

> [!NOTE]
> 无法通过 `!!mirror start` 启动镜像服时，按以下步骤检查。下文的 `{root_path}`、`{terminal_name}`、`{launch_command}` 为配置文件中对应项的值。
> 1. 在 `root_path` 下手动执行 `launch_command`，确认它能在前台启动镜像服；
> 2. 按代理类型查看启动失败的原因：
>    - `linux`：确认已安装 `screen`。启动命令失败时，插件创建的 screen 会话不会关闭，可以执行 `screen -r {terminal_name}` 进入会话查看报错；
>    - `windows`：启动命令结束后窗口会立即关闭。可以在本 MCDR 的根目录下执行下面的命令，窗口会在命令结束后保留：
>      `cd /d "{root_path}"&&start cmd.exe /S /K "title {terminal_name}&&{launch_command}"`
>    - `subprocess`：执行 `!!mirror log enable`，或设置 `console_log: true`，镜像服的输出会转发到 MCDR 控制台。
> 3. 插件报告错误时（例如找不到 screen、`root_path` 不存在），详情见 MCDR 控制台。

`linux` 代理通过 screen 控制镜像服，`windows` 代理通过镜像服所在的命令提示符窗口控制，`subprocess` 代理通过子进程的标准输入输出控制。所有终端代理都需要正确配置 `port`。MCSM 仍可作为替代控制方式。

> [!WARNING]
> Windows 代理下的 `stop` 命令为实验性功能，请自行承担使用风险。

**enable** `bool`
- 是否启用终端。MCSM 未启用且此选项为 `true` 时，插件通过终端启动镜像服。

**launch_command** `str`
- 需要执行的启动命令。若简单的启动命令无法满足需求，你可以创建一个 `.bat`（或 `.sh`）文件，将启动命令写在该文件中，然后执行该文件。Linux 代理下命令过长（约 700 字节以上）时会被拒绝，同样请改用脚本文件。
- `launch_command` 必须在前台运行镜像服，见[进程记录](./process.md#进程记录)。

**port** `int`
- 镜像服运行的端口，所有终端代理都必须配置，只使用 MCSM 时不需要。插件通过此端口检查镜像服状态。未配置时终端代理不可用，帮助信息中的 `terminal` 会显示为配置错误。

**terminal_name** `str`
- 新命令行终端的标题、新 screen 的名称，或 subprocess 代理日志输出使用的前缀。作为 screen 名称时不能超过 64 字节，也不能包含控制字符。

**proxy_type** `str | null`
- 终端代理类型，替代旧版的 `system` 配置项。可选值为 `linux`、`windows` 和 `subprocess`。设置为 `null` 时，插件根据当前操作系统自动选择 `linux` 或 `windows`。`windows` 只能在 Windows 系统上使用，在其他系统上设置后终端代理不可用。`subprocess` 会在 MCDR 进程内启动镜像服子进程，并支持通过 `!!mirror input` 发送指令。

> [!NOTE]
> 使用 `subprocess` 代理启动镜像服 MCDR 实例时，请在镜像服 MCDR 的配置文件中将 `advanced_console` 设置为 `false`（MCDR 默认为 `true`）。插件加载、重载时发现镜像服 MCDR 开启了 `advanced_console`，会进行提示。
>
> subprocess 代理启动的镜像服是本 MCDR 的子进程。执行 `!!mirror reload`、重载或卸载本插件时，插件会强制终止这样的镜像服。[接管](./process.md#接管镜像服)的镜像服不是插件启动的，不会被终止。

**console_log** `bool`
- 是否默认将 `subprocess` 代理的镜像服控制台日志输出到 MCDR 控制台。此配置仅对 `subprocess` 代理生效。

**auto_recover** `bool`
- 插件加载时，如果记录中没有运行的进程，而 `root_path` 中有未跟踪的 MCDR，是否自动接管它，默认为 `true`。只有恰好找到一个、且配置的端口空闲或由它监听时，插件才会接管，并在控制台列出接管的进程、在游戏内提示一次。其他情况下，以及设置为 `false` 时，插件只提示，可以用 `!!mirror recover` 手动接管。`is_mcdr` 为 `false` 时，插件从不自动接管。见[接管镜像服](./process.md#接管镜像服)。

**java_name** `str`
- `is_mcdr` 为 `false` 时，插件在 `root_path` 中查找未跟踪的服务端，只看进程名与此正则表达式匹配的进程，不区分大小写。默认值匹配 `java`、`javaw`、`java17`、`java21.exe` 等。把 Java 可执行文件改成了其他名字时，请相应修改。

## command：指令配置

```yaml
command:
  permission: # 指令权限配置
  action: # 指令行为配置
```

### permission：指令权限配置

```yaml
permission:
  status: 0
  start: 0
  stop: 2
  kill: 3
  sync: 2
  history: 0
  confirm: 0
  log: "console"
  input: "console"
  recover: 3
```

`int | str`
- 执行各指令所需的最低 MCDR 权限等级，或设置为 `console` 以限制只允许控制台执行。

### action：指令行为配置

```yaml
action:
  status:
    require_confirm: false
  start:
    require_confirm: false
    timeout: 120
  stop:
    require_confirm: true
    timeout: 60
  check_status_interval: 3
  kill:
    require_confirm: true
  sync:
    require_confirm: true
    ensure_server_closed: true
    auto_server_restart: false
    auto_mcdr_stop: false
    save_world:
      # 保存世界配置
      # ...
  history:
    require_confirm: false
    max_history_count: 5
  confirm:
    timeout: 30
    cancel_anymsg: true
```

`sync` 下的各项见[文件同步：停服与重启](./sync.md#停服与重启)。

#### 通用配置

**require_confirm** `bool`
- 此选项为 `true` 时，执行该指令后需要输入 `!!mirror confirm` 以确认操作。
- `start`、`stop`、`kill` 和 `kill -f` 在当前状态下无法执行时，插件直接回复原因，不再要求确认。

#### start / stop

**timeout** `int`
- 启动（停止）指令发出后，镜像服最多需要多少秒完成启动（停止）。在此期间状态显示为`正在启动`（`正在停止`）。镜像服启动较慢时请调大 `start.timeout`。
- 每次启动或停止后，插件在后台等待结果，然后广播`已启动`或`启动未完成`、`已停止`或`停止未完成`，未完成时向执行者说明当前状态。
- 插件发出的启动或停止指令尚未完成时（状态为`正在启动`或`正在停止`，最多持续对应的 `timeout` 秒），无法重载配置文件；启用 MCSM 时，只要面板显示实例正在启动或停止，就无法重载。可以等待状态变化，或先执行 `!!mirror kill`。
- 以上限制只针对 `!!mirror reload`。MCDR 的 `!!MCDR plugin reload` 无法被插件拒绝；在`正在启动`或`正在停止`期间这样重载插件后，不会再广播启动或停止的结果，状态也可能短暂显示为`服务端已停止，MCDR 仍在运行`。请避免在此期间重载插件，或重载后用 `!!mirror status` 查看状态。
- 启用 MCSM 时，面板报告实例运行中后，插件即广播`已启动`，此时服务端可能仍在加载世界。
- `正在停止`期间，`!!mirror stop` 会被拒绝。如果镜像服没有响应停止指令（例如镜像服 MCDR 仍在加载），可使用 `!!mirror stop -r`（`--retry`）立即重新发送，`stop.timeout` 重新计时。
- 同步自动停服（`auto_server_restart`、`auto_mcdr_stop`）后，最多等待 `stop.timeout` 秒，超时则输出`自动关闭失败`及镜像服当前状态。

#### check_status_interval

**check_status_interval** `int`
- 等待镜像服状态变化（例如同步前等待其停止、启动后等待其运行）时，两次检查状态之间的最长间隔（秒）。启用 MCSM 时按此间隔查询 MCSM。

#### history

**max_history_count** `int`
- 最多保存多少条同步历史。设置为 `-1` 以不限制最大数量，设置为 `0` 以禁用同步历史功能。默认最多保存 `5` 条。
- 只记录已经开始的同步，被拒绝、失败的同步也会记录。因镜像服状态不允许等原因而没有开始的同步，不会记录。

#### confirm

玩家只能确认自己执行的指令。

**timeout** `int`
- 需确认的指令经过多少秒后超时取消。若执行某指令后超过 `timeout` 秒，该玩家未进行任何操作，则此指令超时，自动取消。

**cancel_anymsg** `bool`
- 若玩家执行某指令后发送了除 `confirm` 指令外的消息，则此指令操作自动取消。除此之外，若玩家执行了某指令后又执行了对应镜像服的其他指令，则先前执行的指令自动取消。

## display：显示配置

```yaml
display:
  server_name: Mirror
  protected_process_info: []
```

**server_name** `str`
- "镜像服"的名称，用以在显示时区分不同的镜像服。

**protected_process_info** `list`
- 游戏内消息中不显示的进程信息，可选 `name`（进程名）和 `pid`，默认为空。它影响 `kill -f` 列出的进程和 `status` 提到的进程。两项都填写时只显示进程数量。控制台始终显示进程名、PID 和命令行；命令行和路径在任何情况下都不会出现在游戏内消息中。

## 多镜像服配置文件示例

```yaml
'!!mirror':
  root_path: ./Mirror
  is_mcdr: true

  mcsm:
    enable: true
    url: http://127.0.0.1:23333/
    uuid: 71154??????????0a1a2f4dd90695609
    remote_uuid: 6e927??????????999f0e66bc404071b
    apikey: b8f???????????????????????????ade

  terminal:
    enable: false
    launch_command: python -m mcdreforged
    port:
    terminal_name: Mirror
    proxy_type:
    console_log: false
    auto_recover: true
    java_name: '^javaw?\d*(\.exe)?$'

  sync:
    world:
    - world
    extra_patterns: []
    source: ''
    target: []
    missing:
      source_world: refuse
      target: refuse
      target_world: create
      extra_pattern: skip
    concurrency: 4
    ignore_patterns:
    - session.lock
    retain_patterns: []

  command:
    permission:
      status: 0
      start: 0
      stop: 2
      kill: 3
      sync: 2
      history: 0
      confirm: 0
      log: console
      input: console
      recover: 3
    action:
      status:
        require_confirm: false
      start:
        require_confirm: false
      stop:
        require_confirm: true
      kill:
        require_confirm: true
      sync:
        require_confirm: true
        ensure_server_closed: true
        auto_server_restart: true
        auto_mcdr_stop: false
        save_world:
          turn_off_auto_save: true
          commands:
            save_all_worlds: save-all flush
            auto_save_off: save-off
            auto_save_on: save-on
          saved_world_regex: ^Saved the game$
          save_world_max_wait_sec: 60
      history:
        require_confirm: false
        max_history_count: 5
      confirm:
        timeout: 30
        cancel_anymsg: true

  display:
    server_name: Mirror

'!!mirror2':
  root_path: ./Mirror2
  mcsm:
    uuid: 83011??????????49c1133fc08a41b80
  display:
    server_name: Mirror2

'!!mirror3':
  root_path: ./Mirror3
  mcsm.enable: false
  terminal:
    enable: true
    port: 30002
    terminal_name: Mirror3
  display.server_name: Mirror3
```

后续条目会继承第一个条目的 `root_path`，因此每个镜像服都要填写自己的 `root_path`。
