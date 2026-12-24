# 镜像服状态与接管

本页适用于 terminal 代理（`linux`、`windows`、`subprocess`）。启用 MCSM 时，状态由 MCSManager 面板提供。

## 进程记录

插件只根据**记录中的进程**（插件启动或接管的进程）和配置的 `port` 判断镜像服状态。通过 terminal 代理启动镜像服时，插件会记录启动的进程，之后也会把它们新启动的子进程加入记录。记录保存在 `config/mirror_mcsmcdr/<指令前缀>/process.json`，重载插件后仍然有效。

> [!IMPORTANT]
> `launch_command` 必须在前台运行镜像服。不要在命令或脚本中让镜像服脱离启动它的进程，例如 `nohup ... &`、`setsid`、`start` 或 `screen -dm`。脱离的进程不在记录中，插件无法判断和控制它们。

## 状态

`!!mirror status` 会向所有人广播状态，并只向执行者发送详情：记录中的进程、端口，以及状态的说明和可用的操作。

| 状态 | 含义 | 可用的操作 |
|------|------|------------|
| 已停止 | 记录中的进程都已退出，端口未被占用 | `start`、`sync` |
| 正在启动 | 已发送启动指令，或服务端进程在运行但端口尚未打开 | `kill`、`kill -f` |
| 正在运行 | 端口由记录中的进程监听 | `stop`、`kill`、`kill -f`；开启 `auto_server_restart` 时可 `sync` |
| 正在停止 | 已发送关闭指令，或服务端已关闭端口（例如在镜像服自己的控制台中停服），正在等待进程退出 | `kill`、`kill -f`；插件发出停止指令后进程仍未开始退出时可 `stop -r` |
| 服务端已停止, MCDR仍在运行 | 服务端已退出，MCDR 空闲或正在退出 | `start`、`stop`、`kill`、`kill -f`；开启 `auto_mcdr_stop` 时可 `sync` |
| 状态未知 | 端口被插件未跟踪的进程占用 | `kill -f` |
| 状态未知 | `root_path` 中有未跟踪的 MCDR（`is_mcdr` 为 `false` 时为 Java 进程）在运行，见[未跟踪的镜像服](#未跟踪的镜像服) | `recover` |

`服务端已停止, MCDR仍在运行`时，`start` 和 `stop` 不会再启动一个镜像服，而是向仍在运行的 MCDR 输入指令：`start` 在这个 MCDR 中启动服务端，`stop` 让 MCDR 退出。

状态后还可能附带以下异常：
- **已失去控制台**：记录中的进程仍在运行，但插件已无法向它们发送命令（screen 或命令提示符窗口已关闭，或重载插件后 subprocess 代理失去了子进程）。只能使用 `kill -f`；
- **未找到 MCDR 进程**：`is_mcdr` 为 `true`，服务端在运行，但记录中没有 MCDR 进程。可以使用 `kill` 或 `kill -f`；
- **已分离**：启动命令已结束，但 screen 或终端仍在。可以使用 `kill` 或 `kill -f`。

服务端进程在运行、端口却一直没有打开时，状态会停在`正在启动`。请检查 `port` 是否与镜像服的 `server-port` 一致。

## 未跟踪的镜像服

不是本插件启动的镜像服（例如手动启动的，或旧版本插件启动的）不在记录中：
- 端口被占用时，状态为`状态未知`；
- 端口未被占用时（镜像服正在启动、正在停止，或服务端已在 MCDR 内停止），插件在 `!!mirror status`、`start` 和 `sync` 时查找 `root_path` 中未跟踪的 MCDR（`is_mcdr` 为 `false` 时查找 Java 进程）。找到时状态为`状态未知`，拒绝 `start` 和 `sync`。插件只能查找与它属于同一用户的进程。

这样的镜像服可以用 `!!mirror recover` 接管。

## 接管镜像服

`!!mirror recover` 查找工作目录为 `root_path`、不在记录中的 MCDR，把它和它启动的进程写入记录。接管之后，插件像对待自己启动的镜像服一样判断状态、执行 `stop`、`kill` 和同步。

`is_mcdr` 为 `false` 时，插件查找的是工作目录为 `root_path` 的 Java 进程，进程名由 [`java_name`](./configuration.md#terminal通过命令行启动镜像服终端的配置) 决定。只监听配置端口、工作目录不是 `root_path` 的进程不会被接管：端口配置错误时，它可能是别的服务端。

- 只找到一个时，插件会列出它，并要求 `!!mirror confirm` 确认；找到多个时，插件会列出它们，请用 `!!mirror recover <pid>` 指定其中一个，指定 PID 时不需要确认；
- 以下情况不会接管：
  - 配置的端口被这个 MCDR 及其子进程以外的进程占用；
  - 记录中仍有运行的进程；
  - 同步正在进行。
- 接管后，插件向 MCDR 所在的控制台输入指令：
  - `windows` 代理：MCDR 所在的控制台窗口；
  - `linux` 代理：MCDR 所在的 screen 会话和窗口，可以是用户自己的、有多个窗口的会话；
  - `subprocess` 代理，或 MCDR 不在控制台或 screen 中：没有控制台，接管后状态带有`已失去控制台`，只能用 `kill -f` 结束。
- 控制台不属于插件：`kill` 和 `kill -f` 只结束 MCDR 及其子进程，不关闭用户的命令行窗口或 screen 会话。

插件加载时也会查找一次，并按 [`auto_recover`](./configuration.md#terminal通过命令行启动镜像服终端的配置) 自动接管或只提示。自动接管只接管 MCDR，不会连同终端一起接管。

`recover` 默认需要权限等级 3，可通过 `command.permission.recover` 修改。MCSManager 不提供此指令。

### 连同终端一起接管

`!!mirror recover -a`（或 `--full`）在接管 MCDR 的同时，接管它所在的终端，之后插件像对待自己启动的终端一样关闭它。终端是指：
- `linux` 代理：MCDR 所在的整个 screen 会话，包括其他窗口；
- `windows` 代理：MCDR 所在控制台窗口中最外层的进程，例如双击 `start.bat` 时的 `cmd.exe`、Windows Terminal 标签页中的 `pwsh.exe`。

以下情况不会接管，请改用 `!!mirror recover`：
- 找不到这样的终端，例如 MCDR 不在 screen 中，或 MCDR 独占一个控制台窗口；
- 本 MCDR 也在这个终端中运行（例如两个 MCDR 在同一个 screen 会话的不同窗口中），因为关闭终端会同时结束本 MCDR。

接管前，插件会列出终端中的所有进程，即使指定了 PID 也需要 `!!mirror confirm` 确认。已经用 `!!mirror recover` 接管了 MCDR 时，可以再执行 `!!mirror recover -a` 接管它所在的终端。

> [!WARNING]
> 接管后，终端中的所有进程都会加入记录，`kill -f` 会结束它们并关闭终端，包括其他 screen 窗口中与镜像服无关的程序。

镜像服退出后终端中只剩 shell 时，状态为`已停止`。插件发出的 `stop`、`kill`（包括同步时的自动停服）完成后，插件随即关闭终端；镜像服在自己的控制台中停止时，插件在下一次 `start` 之前关闭终端。请从窗口最外层的 shell 启动镜像服，不要在嵌套的 shell 中启动（例如在 shell 中再执行 `bash` 后启动），否则镜像服退出后插件可能仍认为它在运行（`is_mcdr` 为 `true` 时状态带有`未找到 MCDR 进程`），需要用 `kill -f` 结束。

## 强制终止

`!!mirror kill -f`（或 `--force`）适用于所有 terminal 代理。它会强制终止记录中的全部进程（Linux 代理随后关闭 screen）；状态未知时，还会终止占用配置端口、但插件未跟踪的进程。

- 执行前，插件会向执行者列出这些进程。执行时若出现了未列出的进程，则不会终止任何进程，需要重新执行；
- 插件只能读取当前用户有权查看的进程。端口被无法读取 PID 的进程（例如其他用户的进程）占用时，不会终止任何进程。

> [!IMPORTANT]
> 请确认 `port` 配置正确，避免终止其他服务。
