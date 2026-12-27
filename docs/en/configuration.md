# Configuration reference

> [!TIP]
> The configuration file is long. We recommend reading the [Quick Start](./quickstart.md) first, then using this page as a reference.

The configuration file supports hot reloading and automatic completion. When a new version adds an option, the plugin automatically fills in its default value in your old configuration file.

```yaml
"!!mirror":
  root_path: # Directory of the mirror server
  is_mcdr: # Whether the mirror server is run by MCDR
  mcsm: # MCSManager configuration
  terminal: # Configuration for starting the mirror server through a terminal
  sync: # Save synchronization configuration
  command:
    permission: # Command permission configuration
    action: # Command behavior configuration
  display: # Display configuration
```

`sync` and the pre-sync backup have many options; see [File synchronization](./sync.md) and [Pre-sync backup](./backup.md).

## Malformed file

When the configuration file is not valid YAML, the plugin leaves it unchanged and prints its path, the line and column of the error, and the reason in the console:

- If this happens while the plugin loads, no command is registered. Fix the file, then run `!!MCDR plugin reload mirror_mcsmcdr` to reload the plugin.
- If this happens on `!!mirror reload`, the plugin keeps using the previous configuration. Fix the file and run the command again.

## Unknown keys

When the plugin loads its configuration, it removes the keys it does not know from the configuration file (including removed keys and misspelt ones). It lists each of them with its path and value in the console and tells the game once. Before that, the original file is backed up as `config.yml.<time>-<content hash>.bak` in the same folder.

## Mirror entries and inheritance

The first mirror entry is the base configuration. Later entries inherit its values and only need to contain overrides.

**Example**

Control mirror server 2 through `!!mirror2`, set its instance ID to `abc123`, and change its server name to `Mirror2`:

```yaml
"!!mirror":
  # ...
"!!mirror2":
  mcsm:
    uuid: abc123
  display:
    server_name: Mirror2
```

Alternatively, thanks to YAML, you can write it in a simpler form:

```yaml
"!!mirror":
  # ...
"!!mirror2":
  mcsm.uuid: abc123
  display.server_name: Mirror2
```

The parameters not set in `!!mirror2` are inherited from the first `!!mirror` entry. For example, an unset `mcsm.url` inherits `"http://127.0.0.1:23333/"` from `!!mirror`.

For a complete example, see [Example of multi-mirror configuration](#example-of-multi-mirror-configuration).

## root_path and is_mcdr

```yaml
root_path: "./Mirror"
is_mcdr: true
```

**root_path** `str`
- The directory of the mirror server, relative to the MCDR root of this server, or absolute. It must not be empty.
  - The terminal proxies run `launch_command` in it, and `!!mirror recover` looks for the mirror server in it;
  - With `is_mcdr` set to `true`, it is the mirror's MCDR directory, the one that contains its `config.yml`. An empty `sync.target` then means the mirror MCDR's `working_directory` under it, and the pre-sync backup looks for the mirror's PrimeBackup in its plugin directories;
    - To derive the sync target and to locate PrimeBackup, the plugin reads only the `config.yml` in it. If the mirror MCDR is started with another config file (e.g. `launch_command` is `python -m mcdreforged start --config custom.yml`), set `sync.target`; the pre-sync backup is not supported in this case;
  - With `is_mcdr` set to `false`, it is the server's own directory, and an empty `sync.target` means this directory itself.

**is_mcdr** `bool`
- Whether the mirror server is run by MCDReforged. Defaults to `true`; set it to `false` for a plain server. With `false`, the [pre-sync backup](./backup.md) is not supported, and the plugin never adopts an untracked server when it loads.
- It also decides what `stop` and `kill` send to the mirror server: with `true`, `stop` sends `!!MCDR server stop_exit`; with `false`, `stop` sends Minecraft's `stop` command.

## mcsm: MCSManager configuration

If you have any questions about this section, please refer to the [MCSManager Documentation](https://docs.mcsmanager.com/#/zh-cn/apis/readme).

```yaml
mcsm:
  enable: false
  url: "http://127.0.0.1:23333/"
  uuid: 
  remote_uuid: 
  apikey: 
```

With MCSM enabled, the `terminal` configuration has no effect.

**enable** `bool`
- Whether to enable MCSM. You need to set this option to `true` after completing the configuration of this section.

**url** `str`
- The access address of the MCSManager panel, that is, the address for requesting the API.

**uuid** `str`
- The ID of the server instance, that is, the UID displayed by the instance.

**remote_uuid** `str`
- The ID of the remote node, that is, the GID displayed by the instance.

**apikey** `str`
- The key required to call the API interface, which can usually be viewed in the user interface.

## terminal: Starting the mirror server through a terminal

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

When `proxy_type` is `linux`, the plugin creates a new screen; when it is `windows`, it creates a new command prompt; and when it is `subprocess`, it starts the mirror server as a child process inside MCDR. The screen or terminal created by the Linux/Windows proxies is closed automatically after the mirror server stops.

> [!NOTE]
> If `!!mirror start` cannot start the mirror server, check the following. `{root_path}`, `{terminal_name}` and `{launch_command}` below are the values of the corresponding options.
> 1. Run `launch_command` by hand under `root_path`, and confirm that it starts the mirror server in the foreground;
> 2. Find out why the start failed, depending on the proxy type:
>    - `linux`: make sure `screen` is installed. When the launch command fails, the screen session the plugin created stays open; run `screen -r {terminal_name}` to enter it and read the error;
>    - `windows`: the window closes as soon as the launch command ends. Run the following command in the root directory of this MCDR to keep the window open after the command ends:
>      `cd /d "{root_path}"&&start cmd.exe /S /K "title {terminal_name}&&{launch_command}"`
>    - `subprocess`: run `!!mirror log enable`, or set `console_log: true`, to forward the mirror server's output to the MCDR console.
> 3. When the plugin reports an error (such as screen not found, or `root_path` missing), see the MCDR console for details.

The `linux` proxy controls the mirror server through screen, the `windows` proxy through the command prompt window it runs in, and the `subprocess` proxy through the child process's standard input and output. Every terminal proxy requires a correctly configured `port`. MCSM can still be used as an alternative control method.

> [!WARNING]
> The `stop` command under the Windows proxy is experimental; use it at your own risk.

**enable** `bool`
- Whether to enable the terminal. When MCSM is not enabled and this option is `true`, the plugin starts the mirror server through the terminal proxy.

**launch_command** `str`
- The startup command to execute. If a simple command cannot meet your requirements, you can create a `.bat` (or `.sh`) file, write the startup command in it, then execute the file. The Linux proxy rejects a command that is too long (above roughly 700 bytes); use a script file in that case as well.
- `launch_command` must run the mirror server in the foreground, see [Process record](./process.md#process-record).

**port** `int`
- The mirror server port, required for every terminal proxy and not needed with MCSM only. The plugin checks the mirror status through it. Without it the terminal proxy is unavailable and the help message shows `terminal` as misconfigured.

**terminal_name** `str`
- The title of the new command prompt, the name of the new screen, or the prefix used for subprocess proxy log output. As a screen name it must not exceed 64 bytes or contain control characters.

**proxy_type** `str | null`
- The terminal proxy type, replacing the legacy `system` option. Valid values are `linux`, `windows`, and `subprocess`. When set to `null`, the plugin selects `linux` or `windows` based on the current operating system. `windows` works on Windows only; on another system it makes the terminal proxy unavailable. `subprocess` starts the mirror server as a child process inside MCDR and supports sending commands through `!!mirror input`.

> [!NOTE]
> When using the `subprocess` proxy to start another MCDR instance, set `advanced_console` to `false` in the mirror server MCDR's configuration file (MCDR defaults to `true`). The plugin warns on load and reload when the mirror MCDR has `advanced_console` turned on.
>
> A mirror server started by the subprocess proxy is a child process of this MCDR. `!!mirror reload`, and reloading or unloading this plugin, forcefully terminate it. An [adopted](./process.md#adopting-a-mirror-server) mirror server was not started by the plugin and keeps running.

**console_log** `bool`
- Whether to output the subprocess proxy's mirror server console logs to the MCDR console by default. This option only applies to the `subprocess` proxy.

**auto_recover** `bool`
- Whether the plugin, when it loads with no running process in its record, adopts an untracked MCDR that runs in `root_path`. Defaults to `true`. It adopts only when it finds exactly one, and the configured port is free or listened on by it; it then lists the adopted processes in the console and tells the game once. Otherwise, and with `false`, it only reports what it found; `!!mirror recover` adopts it by hand. With `is_mcdr` set to `false`, nothing is ever adopted automatically. See [Adopting a mirror server](./process.md#adopting-a-mirror-server).

**java_name** `str`
- With `is_mcdr` set to `false`, the plugin looks for an untracked server in `root_path` among the processes whose name matches this regular expression, case-insensitively. The default matches `java`, `javaw`, `java17`, `java21.exe` and the like. Change it if the Java executable goes by another name.

## command: Command configuration

```yaml
command:
  permission: # Command permission configuration
  action: # Command behavior configuration
```

### permission: Command permission configuration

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
- The minimum MCDR permission level required to execute each command, or `console` to allow the console only.

### action: Command behavior configuration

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
      # Save world configuration
      # ...
  history:
    require_confirm: false
    max_history_count: 5
  confirm:
    timeout: 30
    cancel_anymsg: true
```

For the keys under `sync`, see [File synchronization: Stopping and restarting](./sync.md#stopping-and-restarting).

#### General

**require_confirm** `bool`
- With `true`, `!!mirror confirm` has to be entered to confirm the operation after executing the command.
- When the status does not allow `start`, `stop`, `kill` or `kill -f`, the reply says why at once, without asking for confirmation.

#### start / stop

**timeout** `int`
- How many seconds the mirror server may take to start (stop) after the command was sent. Meanwhile its status is shown as `starting` (`stopping`). Increase `start.timeout` if the mirror server starts slowly.
- After every start or stop, the plugin waits for the result in the background, then broadcasts `has started` or `start not completed`, `has stopped` or `stop not completed`; when not completed, it tells the sender the current status.
- The config cannot be reloaded while a start or stop sent by the plugin is still in progress (status `starting` or `stopping`, at most the matching `timeout` seconds); with MCSM, not while the panel shows the instance starting or stopping. Wait for the status to change, or run `!!mirror kill` first.
- This applies only to `!!mirror reload`. MCDR's `!!MCDR plugin reload` cannot be refused by the plugin; after such a reload while `starting` or `stopping`, the result of the start or stop is no longer broadcast, and the status may briefly show `server stopped, MCDR still running`. Avoid reloading the plugin meanwhile, or check with `!!mirror status` afterwards.
- With MCSM, the plugin broadcasts `has started` as soon as the panel reports the instance running, which may be while the server is still loading its world.
- While `stopping`, `!!mirror stop` is refused. If the mirror server did not respond to the stop command (e.g. the mirror MCDR was still loading), `!!mirror stop -r` (`--retry`) sends it again at once, and `stop.timeout` starts over.
- After an automatic stop for a sync (`auto_server_restart`, `auto_mcdr_stop`), the plugin waits up to `stop.timeout` seconds; past that it outputs `automatic shutdown failed` with the current status of the mirror server.

#### check_status_interval

**check_status_interval** `int`
- The longest gap in seconds between two status checks while waiting for the status to change (e.g. for the mirror server to stop before a sync, or to run after a start). With MCSM, it is how often MCSM is asked.

#### history

**max_history_count** `int`
- The maximum number of synchronization history records to save. Set it to `-1` to remove the limit, or `0` to disable synchronization history. The default is `5`.
- Only syncs that got under way are recorded, refused and failed ones included. A sync that never started, for example because the status of the mirror server did not allow it, is not recorded.

#### confirm

Players can only confirm the commands they have executed.

**timeout** `int`
- How many seconds a command waiting for confirmation is kept. If the player takes no action within `timeout` seconds after executing the command, it is canceled automatically.

**cancel_anymsg** `bool`
- If the player sends a message other than the `confirm` command after executing a command, the operation is canceled automatically. In addition, if the player executes another command of the same mirror server, the previous command is canceled too.

## display: Display configuration

```yaml
display:
  server_name: Mirror
  protected_process_info: []
```

**server_name** `str`
- The name of the "mirror server", used to distinguish between different mirror servers in the display.

**protected_process_info** `list`
- Process details left out of in-game messages: `name` (process name) and/or `pid`, empty by default. It applies to the processes `kill -f` lists and those `status` mentions. With both, only counts are shown. The console always shows the name, PID and command line; command lines and paths never appear in in-game messages.

## Example of multi-mirror configuration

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

Later entries inherit `root_path` from the first one, so every mirror server needs its own `root_path`.
