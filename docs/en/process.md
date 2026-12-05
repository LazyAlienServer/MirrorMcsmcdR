# Mirror server status and adoption

This page applies to the terminal proxies (`linux`, `windows`, `subprocess`). With MCSM enabled, the status comes from the MCSManager panel.

## Process record

The plugin judges the status of the mirror server only from **the processes in its record** (those it started or adopted) and the configured `port`. When a terminal proxy starts the mirror server, the plugin records the processes it started, and later adds the processes they start as well. The record is kept in `config/mirror_mcsmcdr/<command prefix>/process.json` and survives plugin reloads.

> [!IMPORTANT]
> `launch_command` must run the mirror server in the foreground. Do not let the mirror server detach from the process that started it, for example with `nohup ... &`, `setsid`, `start` or `screen -dm`. Detached processes are not in the record, and the plugin can neither judge nor control them.

## Status

`!!mirror status` broadcasts the status, and sends the details to the sender only: the recorded processes, the port, and what the status means and what can be done.

| Status | Meaning | Available actions |
|--------|---------|-------------------|
| stopped | Every recorded process has exited, and the port is free | `start`, `sync` |
| starting | The start command was sent, or the server process is running but the port is not open yet | `kill`, `kill -f` |
| running | The port is held by a recorded process | `stop`, `kill`, `kill -f`; `sync` with `auto_server_restart` |
| stopping | The stop command was sent, or the server has closed the port (for example, it was stopped from the mirror's own console); waiting for the processes to exit | `kill`, `kill -f`; `stop -r` while the processes have not begun to exit after the plugin's stop command |
| server stopped, MCDR still running | The server has exited; MCDR is idle or exiting | `start`, `stop`, `kill`, `kill -f`; `sync` with `auto_mcdr_stop` |
| status unknown | The port is held by an untracked process | `kill -f` |
| status unknown | An untracked MCDR (a Java process with `is_mcdr` set to `false`) is running in `root_path`, see [Untracked mirror servers](#untracked-mirror-servers) | `recover` |

In `server stopped, MCDR still running`, `start` and `stop` do not launch another mirror server; they type a command into the MCDR that is still running: `start` starts the server in that MCDR, and `stop` makes MCDR exit.

One of these anomalies may follow the status:
- **Console lost**: recorded processes are still running, but the plugin can no longer send them commands (the screen or command prompt window is closed, or the subprocess proxy lost its child process after a plugin reload). Only `kill -f` is available;
- **MCDR process not found**: `is_mcdr` is `true` and the server is running, but there is no MCDR process in the record. `kill` and `kill -f` are available;
- **Detached**: the launch command has ended, but the screen or terminal is left. `kill` and `kill -f` are available.

When the server process is running but the port never opens, the status stays at `starting`. Check that `port` matches the mirror server's `server-port`.

## Untracked mirror servers

A mirror server this plugin did not start (started by hand, or by an older version of the plugin) is not in the record:
- While its port is held, the status is `status unknown`;
- While its port is free (the mirror server is starting or stopping, or the server has stopped inside MCDR), the plugin looks for an untracked MCDR in `root_path` (a Java process with `is_mcdr` set to `false`) on `!!mirror status`, `start` and `sync`. If there is one, the status is `status unknown`, and `start` and `sync` are refused. The plugin can only look at processes of its own user.

Such a mirror server can be adopted with `!!mirror recover`.

## Adopting a mirror server

`!!mirror recover` looks for an MCDR whose working directory is `root_path` and that is not in the record, and writes it and the processes it started into the record. From then on the plugin judges its status, and runs `stop`, `kill` and syncs on it, as it does for a mirror server it started itself.

With `is_mcdr` set to `false`, the plugin looks for a Java process whose working directory is `root_path` instead, with a name as [`java_name`](./configuration.md#terminal-starting-the-mirror-server-through-a-terminal) gives. A process that only listens on the configured port, with another working directory, is never adopted: with a wrong port, it may be another server.

- With exactly one found, the plugin lists it and asks for `!!mirror confirm`. With several found, it lists them, and `!!mirror recover <pid>` picks one; no confirmation is asked when a PID is given;
- Nothing is adopted when:
  - the configured port is held by a process outside this MCDR and its children;
  - the record still holds running processes;
  - a sync is in progress.
- Once adopted, the plugin types commands into the console the MCDR runs in:
  - `windows` proxy: the console window of the MCDR;
  - `linux` proxy: the screen session and window of the MCDR, which may be the user's own session with several windows;
  - `subprocess` proxy, or an MCDR outside any console or screen: there is no console; after adopting, the status carries `Console lost`, and only `kill -f` can end it.
- The console does not belong to the plugin: `kill` and `kill -f` end only the MCDR and its children, and leave the user's command prompt window or screen session open.

The plugin also looks once when it loads, and adopts or only reports what it finds according to [`auto_recover`](./configuration.md#terminal-starting-the-mirror-server-through-a-terminal). Adopting automatically takes in the MCDR only, never its terminal.

`recover` requires permission level 3 by default; change it with `command.permission.recover`. It is not offered with MCSManager.

### Adopting the terminal too

`!!mirror recover -a` (or `--full`) adopts the terminal the MCDR runs in together with the MCDR; from then on the plugin closes that terminal as it closes a terminal it started itself. The terminal is:
- `linux` proxy: the whole screen session of the MCDR, its other windows included;
- `windows` proxy: the outermost process in the console window of the MCDR, such as the `cmd.exe` of a double-clicked `start.bat`, or the `pwsh.exe` of a Windows Terminal tab.

Nothing is adopted in these cases; use `!!mirror recover` instead:
- There is no such terminal, for example when the MCDR is not in a screen, or has a console window to itself;
- This MCDR runs in that terminal too (for example both MCDRs in different windows of one screen session), since closing the terminal would end this MCDR as well.

Before adopting, the plugin lists every process in the terminal, and asks for `!!mirror confirm` even when a PID is given. An MCDR already adopted with `!!mirror recover` can be adopted again with `!!mirror recover -a` to take in its terminal.

> [!WARNING]
> Once adopted, every process in the terminal is in the record, and `kill -f` ends them all and closes the terminal, unrelated programs in other screen windows included.

When only shells are left in the terminal after the mirror server has exited, the status is `stopped`. Once a `stop` or `kill` issued by the plugin completes (including the automatic stop for a sync), the plugin closes the terminal right away; when the mirror server was stopped from its own console, the plugin closes the terminal before the next `start`. Start the mirror server from the window's outermost shell, not from a nested shell (such as one started by running `bash` in the shell); otherwise the plugin may still take it for running after it exits (with `is_mcdr: true`, the status carries `MCDR process not found`), and you need `kill -f` to end it.

## Force kill

`!!mirror kill -f` (or `--force`) is available for every terminal proxy. It forcefully terminates every process in the record (the Linux proxy then closes the screen); when the status is unknown, it also terminates untracked processes holding the configured port.

- The plugin lists these processes to the sender first. If a process that was not listed turns up when the kill runs, nothing is terminated, and the command has to be run again;
- The plugin can only read processes the current user is allowed to inspect. When the port is held by a process whose PID cannot be read (such as a process of another user), nothing is terminated.

> [!IMPORTANT]
> Confirm that `port` is correct to avoid terminating other services.
