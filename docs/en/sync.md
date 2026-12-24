# File synchronization

`!!mirror sync` synchronizes the worlds of the source server to the mirror server. The plugin compares file hashes, copies only the files that differ, and deletes the files that only the mirror has. A sync cannot be undone; for a backup, see [Pre-sync backup](./backup.md).

## Configuration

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

In `sync`, `./` refers to the MCDReforged root directory where the server is located. A possible layout:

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

### Pattern syntax

Each entry of `world`, `extra_patterns`, `ignore_patterns` and `retain_patterns` is a [gitignore](https://git-scm.com/docs/gitignore) pattern, written as in the same-named (or corresponding) setting of the mirror's PrimeBackup. Patterns are case-sensitive. A pattern starting with `!` excludes; it selects nothing by itself.

### world

**world** `list`
- The worlds to synchronize. As PrimeBackup's `backup.targets`, the patterns are matched against the names of the source server directory's top-level entries only. Plain directory names such as `world` and `world_nether` do; `world*`, or an exclusion such as `!world_the_end`, work as well.
- Do not end a pattern with `/`: only the name is matched, so `world/` selects no directory.
- Only directories are selected. A top-level file a pattern matches is not synchronized, and the console says so; synchronize files through `extra_patterns`.
- After a sync, a world in the target is what it is in the source: files and directories only the target world has are deleted (except those `retain_patterns` matches).
- A pattern that selects no directory is handled by `missing.source_world`.

### extra_patterns

**extra_patterns** `list`
- Files or directories to synchronize outside the worlds, such as `config/carpet.conf` or `config/`. Paths are relative to the server directory, and a pattern is matched at any depth; matches inside a world do not count, as the worlds are up to `world`.
- A selected directory is synchronized as a whole, like a world; a selected file is overwritten when its content differs. Paths only the target has stay as they are. Missing parent directories in the target are created.
- When a path is a file on one side and a directory on the other, between the source server and a target, the plugin refuses the sync before stopping the mirror. When this only comes about while the mirror is stopping, the plugin refuses the sync before copying.
- When empty, nothing outside the worlds is walked. Keep what `extra_patterns` selects small: with the pre-sync backup enabled, every sync walks what is outside the worlds in the source server, and MCDR logs a warning when the walk is too slow.
- A pattern that matches nothing is handled by `missing.extra_pattern`.

> [!WARNING]
> Do not select `server.properties` with `extra_patterns`: the mirror's port and other settings would be overwritten by those of the main server.

### source and target

**source** `str`
- The source server directory. When empty, the [working directory](https://mcdreforged.readthedocs.io/en/latest/configuration.html#working-directory) of this MCDR (`working_directory`, `server` by default) is used; usually there is no need to set it. Files are synchronized from `source/world` to `target/world`.

**target** `str | list`
- The target server directory: a string for one directory, a list for several. The plugin synchronizes a copy of the source files into each target directory.
- When empty, it is derived from [`root_path`](./configuration.md#root_path-and-is_mcdr): with `is_mcdr` set to `true`, the mirror MCDR's `working_directory` under `root_path` (if the mirror's `config.yml` cannot be read, the sync is refused); with `is_mcdr` set to `false`, `root_path` itself. With the default config it is `./Mirror/server`.
- When a path to synchronize in the source server and one in a target are the same or one is inside the other, or the same holds for the paths to synchronize in two targets, the plugin refuses the sync before stopping the mirror. Target directories themselves may be nested, as long as the paths to synchronize do not overlap.

### missing

**missing**
- What to do about what the sync config names but does not exist. All of it is judged before the mirror is stopped:
  - `refuse`: the sync is refused and recorded as failed;
  - `skip`: the entry is left out and the rest is synchronized. The game is told only how many were skipped; their paths go to the console.
- A sync that would skip everything is refused instead of being reported as identical.

| Key | When | Values | Default |
|---|---|---|---|
| `source_world` | A `world` pattern selects no directory in the source server (also when it matches only files; put files in `extra_patterns`) | `refuse`; `skip`: the target's world of that name stays as it is | `refuse` |
| `target` | A target directory does not exist | `refuse`; `skip`; `create`: makes the last component only, never nested directories, and refuses when its parent does not exist either | `refuse` |
| `target_world` | A target directory exists but lacks a world to sync | `create`; `refuse` | `create` |
| `extra_pattern` | An `extra_patterns` pattern matches nothing | `skip`; `refuse` | `skip` |

- A target path that is a file always refuses the sync.
- When a directory to synchronize cannot be read (e.g. no permission), the plugin refuses the sync before stopping the mirror; the paths and reasons go to the console. Only the top level of the selected worlds and directories is checked; a deeper directory that cannot be read makes the sync fail after the mirror is stopped, and the mirror may hold an incomplete copy.
- When a path to synchronize disappears from the source server after the mirror is stopped, the sync stops and is recorded as failed. The target's copy is not emptied, but the mirror may hold an incomplete copy.
- When a target directory that `missing.target: create` is to make has appeared while the mirror was stopping, its content may not be backed up: the plugin refuses the sync before copying and removes the empty target directories it made in this attempt.

### concurrency

**concurrency** `int`
- The number of threads performing hash calculations during synchronization.

### ignore_patterns and retain_patterns

**ignore_patterns** `list`
- Paths that are not synchronized and are deleted in the target, as PrimeBackup's `backup.ignore_patterns`. Paths are relative to the server directory; the patterns apply inside the synchronized worlds and what `extra_patterns` selects. `session.lock` by default.

**retain_patterns** `list`
- Paths that are not synchronized, the target's own copy kept as it is, as PrimeBackup's `backup.retain_patterns`. Meant for the mirror's own settings files, such as `carpet.conf` and `pca.conf` of the `carpet` and `plus-carpet-addition(PCA)` mods (a pattern without `/` matches at any depth).
- A path matched by both `ignore_patterns` and `retain_patterns` is retained.
- On a case-insensitive file system (e.g. Windows, macOS), a target entry may be spelt with a different case than in the source server (e.g. `Carpet.conf`). The patterns then match against the source name or the target's actual name; a match on either applies.
- When a path is a file in the source server and a directory in the target that holds content kept by `retain_patterns`, the plugin leaves that directory as it is, does not copy the file, and says so on the console.

### backup

**backup** pre-sync backup, see [Pre-sync backup](./backup.md).

## Symbolic links

> [!WARNING]
> The plugin follows symbolic links and Windows directory junctions without special handling:
> - When a synchronized path in a target holds a link, the plugin deletes the files the source server lacks where the link points, and writes the source server's files into it. For example, a `datapacks` directory linked into several servers is changed for all of them by a sync;
> - For a Windows directory junction that only the target has, the plugin deletes the contents of where it points;
> - Links in the source server are followed as well; the plugin only reads what they point to.
>
> Do not place links in synchronized paths; where you must, put those paths in `retain_patterns` (without a trailing `/`) so that the sync leaves them alone.

## Stopping and restarting

While a sync is in progress (from the automatic stop, the wait, the backup and the copy to the restart afterwards), `!!mirror start` is refused, so that the mirror server cannot start during the copy. `stop`, `kill` and `kill -f` are not affected.

These keys are under `command.action.sync`:

**ensure_server_closed** `bool`
- With `true`, the mirror server must be `stopped` to sync. `server stopped, MCDR still running` is refused unless `auto_mcdr_stop` is on, until MCDR exits, is told to exit with `!!mirror stop`, or is ended with `!!mirror kill`.
- With `false`, the sync runs whether the mirror server has stopped or not.

**auto_server_restart** `bool`
- Takes effect only when `ensure_server_closed` is `true`. With `true`, if the mirror server is `running` when syncing, the plugin stops it, waits for MCDR to exit as well, syncs, and restarts the mirror server afterwards. For how long it waits, see [`stop.timeout`](./configuration.md#start--stop).
- Do not reload or unload this plugin while a sync runs: once unloaded, the plugin does not restart the mirror server, and the reloaded plugin may accept a new `start` or `sync` while the old sync is still copying.

**auto_mcdr_stop** `bool`
- Takes effect only when `ensure_server_closed` is `true`. With `true`, if the mirror server is `server stopped, MCDR still running` when syncing, the plugin makes MCDR exit before the sync. Nothing is restarted afterwards, since the server was not running before. For how long it waits, see [`stop.timeout`](./configuration.md#start--stop).

**save_world** Save world configuration, *generally no need to change*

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
- Turn off auto save when saving the world.

**commands** Related commands
- **save_all_worlds** `str`: command to save the world;
- **auto_save_off** `str`: command to turn off auto save;
- **auto_save_on** `str`: command to turn on auto save.

**saved_world_regex** `str`
- Regular expression matching the server's "world saved" log.

**save_world_max_wait_sec** `int`
- The maximum waiting time (seconds) for saving the world. After the timeout, the plugin skips saving the world and synchronizes.
