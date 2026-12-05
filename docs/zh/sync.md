# 文件同步

`!!mirror sync` 把源服务端的世界同步到镜像服。插件比对文件的哈希值，只复制不同的文件，并删除只存在于镜像服中的文件。同步无法撤销，需要备份时见[同步前备份](./backup.md)。

## 配置

```yaml
sync:
  world:
    - "world"
  extra_patterns: []
  source: ""
  target: []
  missing:
    source_world: refuse
    target: refuse
    target_world: create
    extra_pattern: skip
  concurrency: 4
  ignore_patterns:
    - "session.lock"
  retain_patterns: []
  backup:
    enable: false
    timeout: 600
    confirm_on_warning: true
```

在 `sync` 中，`./` 即指服务端所在的 MCDReforged 根目录，一个可能的目录结构如下：

```
mcdr_root (./)
 ├─ config
 ├─ logs
 ├─ plugins
 ├─ server (./server)
 |   └─ world
 └─ Mirror
     └─ server (./Mirror/server)
         └─ world
```

### 规则写法

`world`、`extra_patterns`、`ignore_patterns`、`retain_patterns` 中的每一项都是一条 [gitignore](https://git-scm.com/docs/gitignore) 规则，写法与镜像服 PrimeBackup 中同名（或对应）的设置相同。规则区分大小写。以 `!` 开头的规则用来排除，它自己不选中任何内容。

### world

**world** `list`
- 要同步的世界，与 PrimeBackup 的 `backup.targets` 一样，只与源服务端目录第一层条目的名字匹配。直接书写目录名即可，如 `world`、`world_nether`；也可以书写 `world*`，或者用 `!world_the_end` 排除。
- 规则末尾不要加 `/`：只匹配名字，`world/` 选不中任何目录。
- 只选中目录。被匹配到的第一层文件不会同步，控制台会提示；文件请用 `extra_patterns` 同步。
- 同步后，目标中的世界与源一致：只存在于目标世界中的文件和目录会被删除（`retain_patterns` 匹配到的除外）。
- 一条规则没有选中任何目录时，按 `missing.source_world` 处理。

### extra_patterns

**extra_patterns** `list`
- 世界以外要同步的文件或目录，如 `config/carpet.conf`、`config/`。路径相对于服务端目录，规则在任意层级匹配；世界内部的匹配不算，世界只由 `world` 决定。
- 选中的目录与世界一样整体同步；选中的文件在内容不同时覆盖。只存在于目标中的路径保持原样。目标中缺少的上级目录会自动创建。
- 同一个路径在源服务端和目标中，一侧是文件、另一侧是目录时，插件在停止镜像服前拒绝同步。停服期间才出现这种情况时，插件在复制前拒绝同步。
- 留空时，插件不会遍历世界以外的内容。请让 `extra_patterns` 选中的内容尽量少：启用同步前备份时，插件每次同步都要遍历源服务端中世界以外的内容，遍历过慢时 MCDR 会输出警告。
- 一条规则没有匹配到任何内容时，按 `missing.extra_pattern` 处理。

> [!WARNING]
> 不要用 `extra_patterns` 选中 `server.properties`：镜像服的端口等设置会被主服的覆盖。

### source 与 target

**source** `str`
- 源服务端目录。留空时使用本 MCDR 的[工作目录](https://mcdreforged.readthedocs.io/zh-cn/latest/configuration.html#working-directory)（`working_directory`，默认为 `server`），通常无需填写。文件由 `source/world` 同步至 `target/world`。

**target** `str | list`
- 目标服务端目录，只有一个目录时可只写字符串，多个目录需为列表。插件为每个目标目录都同步一份源目录的文件。
- 留空时由 [`root_path`](./configuration.md#root_path-与-is_mcdr) 推导：`is_mcdr` 为 `true` 时，是 `root_path` 下镜像服 MCDR 的 `working_directory`（无法读取镜像服的 `config.yml` 时拒绝同步）；`is_mcdr` 为 `false` 时，就是 `root_path`。默认配置下为 `./Mirror/server`。
- 源服务端与目标中要同步的路径相同或互相包含，或者两个目标中要同步的路径相同或互相包含时，插件在停止镜像服前拒绝同步。目标目录本身可以互相包含，只要要同步的路径不重叠。

### missing

**missing**
- 同步设置中书写了、但实际不存在的内容如何处理，都在停止镜像服前判断：
  - `refuse`：拒绝同步，同步记为失败；
  - `skip`：跳过这一项，其余照常同步。游戏内只提示跳过的数量，路径输出到控制台。
- 所有内容都被跳过时，插件拒绝同步，不会显示为"文件完全相同"。

| 项 | 情况 | 可选值 | 默认值 |
|---|---|---|---|
| `source_world` | `world` 中的一条规则在源服务端没有选中任何目录（只匹配到文件时也算，文件请写入 `extra_patterns`） | `refuse`；`skip`：目标中同名的世界保持原样 | `refuse` |
| `target` | 目标目录不存在 | `refuse`；`skip`；`create`：只创建最后一级目录，不会创建嵌套目录，上级目录也不存在时拒绝同步 | `refuse` |
| `target_world` | 目标目录存在，但其中没有要同步的世界 | `create`；`refuse` | `create` |
| `extra_pattern` | `extra_patterns` 中的一条规则没有匹配到任何内容 | `skip`；`refuse` | `skip` |

- 目标路径是一个文件时，总是拒绝同步。
- 要同步的目录无法读取（例如没有权限）时，插件在停止镜像服前拒绝同步，路径和原因输出到控制台。插件只检查选中的世界和目录的第一层；更深层的目录无法读取时，同步在停止镜像服后出错，镜像服中的内容可能不完整。
- 停止镜像服后，要同步的路径从源服务端消失时，同步中止并记为失败，目标中对应的内容不会被清空，但镜像服中的内容可能不完整。
- `missing.target: create` 要创建的目标目录在停服期间已经出现时，其中的内容可能未经备份，插件在复制前拒绝同步，并删除本次已创建的空目标目录。

### concurrency

**concurrency** `int`
- 同步时进行哈希计算的线程数。

### ignore_patterns 与 retain_patterns

**ignore_patterns** `list`
- 不同步、并在目标中删除的路径，对应 PrimeBackup 的 `backup.ignore_patterns`。路径相对于服务端目录，只在被同步的世界和 `extra_patterns` 选中的内容中起作用。默认为 `session.lock`。

**retain_patterns** `list`
- 不同步、并保留目标中原有内容的路径，对应 PrimeBackup 的 `backup.retain_patterns`。适合放镜像服自己的设置文件，例如 `carpet` 模组和 `plus-carpet-addition(PCA)` 模组的 `carpet.conf`、`pca.conf`（规则中不含 `/` 时在任意层级匹配）。
- 一个路径同时被 `ignore_patterns` 和 `retain_patterns` 匹配时，按 `retain_patterns` 处理。
- 在不区分大小写的文件系统（例如 Windows、macOS）上，目标中条目名字的大小写可能与源服务端不同（例如 `Carpet.conf`）。此时按源服务端中的名字或目标中实际的名字匹配，任一个匹配即生效。
- 源服务端中是文件、目标中同名路径是目录且其中有 `retain_patterns` 保留的内容时，插件保持该目录不变，不复制这个文件，并在控制台提示。

### backup

**backup** 同步前备份，见[同步前备份](./backup.md)。

## 符号链接

> [!WARNING]
> 插件会跟随符号链接和 Windows 目录联接（junction），不做特殊处理：
> - 目标中被同步的路径里有链接时，插件会删除链接指向的位置中源服务端没有的文件，并把源服务端的文件写入其中。例如同一个 `datapacks` 目录链接到了多个服务端时，同步会改动这个共享目录；
> - 只存在于目标中的 Windows 目录联接，插件会删除其指向位置中的内容；
> - 源服务端中的链接同样会被跟随，插件只读取其指向的内容。
>
> 请不要在被同步的路径中放置链接；确实需要时，将这些路径写入 `retain_patterns`（规则不要以 `/` 结尾），同步就不会改动它们。

## 停服与重启

同步进行期间（从自动停服、等待、备份、复制到同步后的重启），`!!mirror start` 会被拒绝，以免镜像服在复制过程中启动。`stop`、`kill` 和 `kill -f` 不受影响。

以下各项位于 `command.action.sync`：

**ensure_server_closed** `bool`
- 此选项为 `true` 时，镜像服必须为`已停止`才能同步。`服务端已停止, MCDR仍在运行`时，未开启 `auto_mcdr_stop` 则拒绝同步，需等待 MCDR 退出，或使用 `!!mirror stop` 让 MCDR 退出、使用 `!!mirror kill` 终止 MCDR。
- 此选项为 `false` 时，无论镜像服是否停止，都直接进行同步。

**auto_server_restart** `bool`
- 此选项仅在 `ensure_server_closed` 为 `true` 时生效。此选项为 `true` 时，如果同步时镜像服`正在运行`，插件会先自动停止镜像服、等待 MCDR 也退出，然后同步，并在同步完成后自动重启镜像服。等待时间见 [`stop.timeout`](./configuration.md#start--stop)。
- 同步进行时请不要重载或卸载本插件：插件卸载后不会再重启镜像服，而重载后的插件可能在旧的同步仍在复制时接受新的 `start` 或 `sync`。

**auto_mcdr_stop** `bool`
- 此选项仅在 `ensure_server_closed` 为 `true` 时生效。此选项为 `true` 时，如果同步时镜像服为`服务端已停止, MCDR仍在运行`，插件会让 MCDR 退出后同步。同步完成后不会重启，因为同步前服务端本来就没有运行。等待时间见 [`stop.timeout`](./configuration.md#start--stop)。

**save_world** 保存世界配置，*一般无需更改*

```yaml
save_world:
  turn_off_auto_save: true
  commands:
    save_all_worlds: save-all flush
    auto_save_off: save-off
    auto_save_on: save-on
  saved_world_regex: '^Saved the game$'
  save_world_max_wait_sec: 60
```

**turn_off_auto_save** `bool`
- 保存世界时关闭自动保存。

**commands** 相关指令
- **save_all_worlds** `str`：保存世界的指令；
- **auto_save_off** `str`：关闭自动保存的指令；
- **auto_save_on** `str`：开启自动保存的指令。

**saved_world_regex** `str`
- 匹配服务端"世界保存完成"日志的正则表达式。

**save_world_max_wait_sec** `int`
- 保存世界的最大等待时间（秒），超时将会跳过世界保存并进行同步。
