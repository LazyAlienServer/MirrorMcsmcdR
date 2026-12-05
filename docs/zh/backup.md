# 同步前备份

```yaml
sync:
  backup:
    enable: false
    timeout: 600
    confirm_on_warning: true
```

同步会覆盖镜像服的世界，并删除只存在于镜像服中的文件，而且无法撤销。设置 `backup.enable: true` 后，每次 `!!mirror sync` 都会先用**镜像服自己的** [PrimeBackup](https://github.com/TISUnion/PrimeBackup) 做一次备份：用它的插件文件、它的存储和它的设置，设置完全按镜像服管理员的配置。

有两条规则：
- **没有备份就不同步。** 无法备份或备份失败时，插件拒绝同步，不复制任何文件。想不备份就同步，请把 `enable` 改为 `false` 并执行 `!!mirror reload`。
- **备份的完整程度取决于镜像服 PrimeBackup 的设置。** 它应当与同步设置等价。不一致时，插件会给出[警告](#警告)，默认要求确认（见 `confirm_on_warning`），然后按现有设置备份。确认即接受风险：同步覆盖的内容中有一部分不在备份里。

## 配置

**enable** `bool`
- 每次同步前是否先备份。默认关闭；为 `false` 时插件不会读取镜像服 PrimeBackup 的任何文件。
- 镜像服的 PrimeBackup 在 [`root_path`](./configuration.md#root_path-与-is_mcdr) 中查找。从镜像服文件中读取的路径（`plugin_directories`、`working_directory`，以及 PrimeBackup 的 `storage_root` 和 `source_root`）都相对于 `root_path`，与镜像服 MCDR 自己的解析方式一致。
- `is_mcdr` 为 `false` 时不支持同步前备份：普通服务端没有 MCDR，也就没有自己的 PrimeBackup。此时开启 `enable` 会拒绝所有同步，加载时控制台也会警告，请关闭 `enable`。

**timeout** `int`
- 备份最多可用的秒数。超时的备份会被终止，插件拒绝同步。

**confirm_on_warning** `bool`
- 出现[警告](#警告)时，是否必须确认后才同步，即使 `command.action.sync.require_confirm` 为 `false`。默认为 `true`。设为 `false` 时警告仍会显示，是否需要确认只由 `require_confirm` 决定。

## 前提条件

- 镜像服运行在 MCDR 下，且其某个 `plugin_directories` 中装有 `>=1.13.0` 的 PrimeBackup。PrimeBackup 必须恰好只有一个（打包的 `.pyz`/`.mcdr`、目录插件或链接目录插件均可；`.disabled` 的不计入）。
- 镜像服的 PrimeBackup 至少被加载过一次，因此其配置文件 `config/prime_backup/config.json` 和 `storage_root` 中的数据库 `prime_backup.db` 已经存在。
- 插件使用运行本 MCDR 的 Python 解释器调用 PrimeBackup，因此该解释器必须装有 PrimeBackup 的 Python 依赖（见其 `requirements.txt`）。

插件加载和执行 `!!mirror reload` 时，会检查上面的条件和下面的警告，结果输出到控制台。这只用于诊断，不会阻止任何操作，每次同步时都会重新检查。

## 同步过程

1. 输入 `!!mirror sync` 时，插件先找到镜像服的 PrimeBackup，缺少插件、配置或数据库时立即拒绝同步。有警告且 `confirm_on_warning` 为 `true` 时，必须确认后才同步。
2. 镜像服停止、镜像服的 MCDR 退出后，插件按镜像服的设置做备份，备注为 `MirrorMcsmcdR pre-sync by <操作者>`。备份失败时拒绝同步，PrimeBackup 输出的最后几行输出到 MCDR 控制台，这次同步记为失败。
3. 备份成功后，插件广播备份编号，然后开始复制。`ensure_server_closed` 为 `true` 时，若镜像服在备份后又被启动，插件拒绝同步。

`!!mirror history` 会显示每次同步的备份编号，备份之后失败的同步也会显示。

同步前备份的判断和警告只针对同步会覆盖的内容：已存在的目标目录、以及要同步到其中的世界和路径。`missing.target: create` 新建的目标目录不参与判断。这些目标目录中都还没有要同步的内容时，没有可丢失的内容，插件跳过备份，直接同步。备份本身仍按镜像服 PrimeBackup 的设置进行。

## 警告

输入 `!!mirror sync` 时，插件会把镜像服的 PrimeBackup 配置与同步配置做比对。游戏内只显示有几项不一致；详情包含路径，只输出到 MCDR 控制台。

| PrimeBackup 设置 | 出现警告的情况 |
|---|---|
| `backup.source_root`；`backup.source_root_use_mcdr_working_directory` 为 `true` 时则是镜像服的 `working_directory` | 它不是已存在的 `sync.target`，或者除它之外还有别的已存在的 `sync.target` 目录 |
| `backup.targets` | `sync.world` 选中的世界和 `sync.extra_patterns` 选中的路径中，有一项的第一层名字没有被它匹配到 |
| `backup.ignore_patterns`、`backup.ignored_files` | 其中有一条规则不在 `sync.ignore_patterns` 或 `sync.retain_patterns` 中 |
| `backup.retain_patterns` | 其中有一条规则不在 `sync.ignore_patterns` 或 `sync.retain_patterns` 中 |
| `backup.reuse_stat_unchanged_file` | 为 `true`：大小和修改时间未变的文件不会被读取 |
| `backup.creation_skip_missing_file` | 为 `true`：备份过程中消失的文件会被跳过 |
| `storage_root` | 位于被同步的路径里面：同步会删除只存在于镜像服中的文件，备份也在其中 |

两个插件都使用默认配置时，不会出现警告。规则按字符串本身比较：写法不同但效果相同的规则（如 `session.lock` 与 `/session.lock`）也会警告。

同步的 `ignore_patterns`、`retain_patterns` 中有以 `!` 开头的规则时，即使规则字符串与 PrimeBackup 相同，这些规则也可能让 PrimeBackup 排除的文件参与同步。插件会找出目标中这样的路径并给出警告，路径和对应的规则输出到控制台。没有以 `!` 开头的规则时不做此检查。

## 恢复

- 同步前备份是镜像服 PrimeBackup 中的普通备份，没有标签，创建者为 `prime_backup:cli`，只能通过备注识别。
- 恢复时使用镜像服的 PrimeBackup，编号见同步消息或 `!!mirror history`：在镜像服中执行 `!!pb back <编号>`。若配置了 `restore.destination_root`，会恢复到该目录，否则恢复到其备份源目录。
- 旧的同步前备份由镜像服 PrimeBackup 的 prune 设置清理，本插件不会删除任何备份。

## 已知限制

- `ensure_server_closed` 为 `false` 时，插件不检查镜像服是否在运行，备份时镜像服的 PrimeBackup 插件可能同时操作同一份存储。不是本插件启动的镜像服可能被误判为已停止，后果相同（见[未跟踪的镜像服](./process.md#未跟踪的镜像服)）。
- 警告在输入指令时检查。从那时到确认之间配置发生的变化，不会再次警告。
- 内容完全相同的同步也会创建一个备份（PrimeBackup 会去重，但备份列表中会多一项）。
- 插件只采信 PrimeBackup 报告的结果，不验证备份能否成功恢复。
- PrimeBackup 缺少部分 Python 依赖时，加载时的检查不一定能发现，第一次备份时才会失败，届时插件拒绝同步。
- 因超时而被终止的备份可能在 PrimeBackup 的存储中留下孤立文件，插件不会清理它们。
