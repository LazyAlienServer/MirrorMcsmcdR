# 从 v1.8.0 及更早版本升级

新版本要求 MCDReforged `>=2.16.0`，请注意升级。

## 运行中的镜像服

升级时镜像服可以保持运行。旧版本启动的镜像服不在新版本的[进程记录](./process.md#进程记录)中，插件加载时会自动接管它，见[接管镜像服](./process.md#接管镜像服)。

- 无法自动接管时，插件会在控制台和游戏内提示，此时请用 `!!mirror recover` 手动接管，或手动停止镜像服；
- `is_mcdr` 为 `false` 时，插件只提示、不自动接管，请用 `!!mirror recover` 手动接管；
- 镜像服不在 screen 或命令行窗口中运行时（例如用 `nohup` 启动的），接管后没有控制台，只能用 `!!mirror kill -f` 结束。

## 配置文件

升级后请检查配置文件。插件会删除它不认识的项，见[配置文件中的未知项](./configuration.md#未知项)。

### 镜像服目录与类型

- `terminal.launch_path` 改为顶层的 [`root_path`](./configuration.md#root_path-与-is_mcdr)，`terminal.is_mcdr` 改为顶层的 `is_mcdr`，`sync.backup.mcdr_path` 已删除（备份改用 `root_path`）。旧的项会被忽略，`root_path` 恢复为默认值 `./Mirror`，`is_mcdr` 恢复为默认值 `true`，请**手动修改**；
- 先前设置了 `terminal.is_mcdr: false` 的普通服务端镜像服，要重新设置 `is_mcdr: false`（后续镜像服会继承第一个镜像服的值）。`is_mcdr` 为 `false` 时不支持同步前备份，启用 `sync.backup.enable` 时拒绝所有同步；
- 镜像服 MCDR 用 `--config` 指定其他配置文件启动时，请填写 `sync.target`，这种情况下不支持同步前备份。

### 控制方式

- `rcon` 配置已删除，旧配置中的 `rcon` 会被忽略。需要跨主机控制镜像服时，请使用 MCSManager；
- 同时启用 `mcsm` 和 `terminal` 时，只使用 MCSM，`terminal` 配置不再生效（subprocess 代理提供的 `log`、`input` 也不可用）。这样可以避免 `kill -f` 和接管镜像服误操作本机上与 MCSM 实例无关的进程；
- `terminal.regex_strict` 已删除。配置的端口被任何插件未跟踪的进程占用时，状态都显示为`状态未知`；
- `subprocess` 代理现在也必须配置 `terminal.port`，未配置时 terminal 代理不可用；
- Windows 上的 `subprocess` 代理改为按 UTF-8 读写镜像服的输入输出，先前版本按系统代码页。`log` 和 `input` 中的中文不再乱码；普通服务端（`is_mcdr` 为 `false`）的编码由 Java 决定，输出不是 UTF-8 时，`log` 中会出现乱码。

### 指令

- `!!mirror execute` 改名为 `!!mirror input`，旧指令不再可用。权限配置 `command.permission.execute` 随之改为 `command.permission.input`，旧的 `execute` 会被忽略，恢复为默认值 `console`；
- `command.action.sync.max_attempt_times` 已删除。同步自动停服后，最多等待 `command.action.stop.timeout` 秒（默认 60 秒，旧版本默认 15 秒）；
- `command.action.sync.check_status_interval` 移到了 `command.action.check_status_interval`。旧位置的值会被忽略，恢复为默认值 `3`；
- `command.permission.abort` 和 `command.action.abort` 已删除，它们从未对应任何指令。

### 同步

- `sync.source` 和 `sync.target` 允许留空，分别使用本 MCDR 的 `working_directory` 和由 `root_path` 推导出的目录。原有的值仍然有效；
- 旧版本中显式书写 `sync.target: []` 时不同步任何内容；新版本中留空表示使用由 `root_path` 推导出的目录，同步会写入该目录。不希望某个镜像服条目进行同步时，请不要执行 `sync`，或将其 `command.permission.sync` 设为高于最高权限等级 `4` 的值（如 `5`），使任何人（包括控制台）都无法执行；
- `sync.world` 现在是 [gitignore 规则](./sync.md#规则写法)。直接书写目录名的含义不变，但区分大小写：旧版本中书写 `World` 也能同步 `world`，现在要书写实际名字，否则拒绝同步。同步时，只存在于镜像服世界中的空目录现在也会被删除；
- `sync.world` 中名字含有 `[`、`]`、`*`、`?`、`!`、`#` 的世界，需要用 `\` 转义并书写在 YAML 单引号中，例如 `world: ['world\[1\]']`。`world/DIM-1` 这样的子路径不再选中任何内容（`world` 只选中第一层目录），请改用 `sync.extra_patterns`；
- `sync.ignore_files` 已删除，改为 `sync.ignore_patterns` 和 `sync.retain_patterns`，旧的值不会迁移，请**手动修改**。旧版本中 `ignore_files` 里的文件（如 `carpet.conf`、`pca.conf`）会保留镜像服中原有的那份，对应现在的 `retain_patterns`；`session.lock` 默认在 `ignore_patterns` 中，镜像服中的 `session.lock` 在同步时会被删除；
- `sync.ignore_inexistent_target_path` 已删除，改为 [`sync.missing`](./sync.md#missing)，旧的值不会迁移。旧的 `true` 对应 `missing.target: create`（现在只创建最后一级目录）；旧的 `false` 会跳过不存在的目标目录，对应 `missing.target: skip`，而新的默认值 `refuse` 会拒绝同步；
- 多个目标中要同步的路径相同或存在嵌套时，旧版本照常同步，新版本在停止镜像服前拒绝同步，见 [source 与 target](./sync.md#source-与-target)。
