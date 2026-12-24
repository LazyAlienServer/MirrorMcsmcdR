# Upgrading from v1.8.0 or earlier

The new version requires MCDReforged `>=2.16.0`; upgrade it if needed.

## A running mirror server

The mirror server can keep running through the upgrade. A mirror server started by an older version is not in the new version's [process record](./process.md#process-record); the plugin adopts it when it loads, see [Adopting a mirror server](./process.md#adopting-a-mirror-server).

- When it cannot be adopted automatically, the plugin says so in the console and in the game; adopt it with `!!mirror recover` then, or stop it by hand;
- With `is_mcdr` set to `false`, the plugin only reports it and never adopts it automatically; adopt it with `!!mirror recover`;
- A mirror server that does not run in a screen or a console window (such as one started with `nohup`) has no console once adopted, and only `!!mirror kill -f` ends it.

## Configuration file

After upgrading, check the configuration file. The plugin removes the keys it does not know, see [Unknown keys](./configuration.md#unknown-keys).

### Mirror server directory and kind

- `terminal.launch_path` becomes the top-level [`root_path`](./configuration.md#root_path-and-is_mcdr), `terminal.is_mcdr` becomes the top-level `is_mcdr`, and `sync.backup.mcdr_path` is removed (the backup uses `root_path`). The old keys are ignored, `root_path` falls back to its default `./Mirror` and `is_mcdr` to its default `true`; **set them by hand**;
- A plain-server mirror that had `terminal.is_mcdr: false` needs `is_mcdr: false` again (later mirror entries inherit the value of the first one). With `is_mcdr` set to `false` there is no pre-sync backup: with `sync.backup.enable` on, every sync is refused;
- When the mirror's MCDR is started with another config file through `--config`, set `sync.target`; the pre-sync backup is not supported then.

### Control methods

- The `rcon` section is removed, and an old `rcon` section is ignored. Use MCSManager to control a mirror server on another host;
- With both `mcsm` and `terminal` enabled, only MCSM is used and the `terminal` section has no effect (`log` and `input`, which only the subprocess proxy offers, are unavailable as well). This keeps `kill -f` and adopting a mirror server from acting on local processes that have nothing to do with the MCSM instance;
- `terminal.regex_strict` is removed. Whenever the configured port is held by any process the plugin does not track, the status is `status unknown`;
- The `subprocess` proxy now requires `terminal.port` as well; without it the terminal proxy is unavailable;
- On Windows the `subprocess` proxy now reads and writes the mirror server's input and output as UTF-8 instead of the system code page, so `log` and `input` show non-ASCII text correctly. For a plain server (`is_mcdr` set to `false`) Java decides the encoding, and output that is not UTF-8 shows garbled text in `log`.

### Commands

- `!!mirror execute` is renamed `!!mirror input`; the old command no longer exists. The permission key `command.permission.execute` becomes `command.permission.input`; an old `execute` key is ignored, and the default `console` applies;
- `command.action.sync.max_attempt_times` is removed. After an automatic stop for a sync, the plugin waits up to `command.action.stop.timeout` seconds (60 by default; 15 in older versions);
- `command.action.sync.check_status_interval` moved to `command.action.check_status_interval`. A value at the old place is ignored, and the default `3` applies;
- `command.permission.abort` and `command.action.abort` are removed; no command ever used them.

### Synchronization

- `sync.source` and `sync.target` may be left empty; they then use this MCDR's `working_directory` and the directory derived from `root_path`. Values already set keep working;
- In older versions an explicit `sync.target: []` synchronized nothing; now empty means the directory derived from `root_path`, and the sync writes there. For a mirror entry that should not sync, do not run `sync`, or set its `command.permission.sync` above the highest permission level `4` (e.g. `5`), so that nobody, the console included, can run it;
- `sync.world` now holds [gitignore patterns](./sync.md#pattern-syntax). A plain directory name keeps its meaning, but matching is case-sensitive: `World` used to sync `world` as well in older versions, now it must be spelt as the directory is, or the sync is refused. A sync now also deletes empty directories that only the mirror's world has;
- A world whose name contains `[`, `]`, `*`, `?`, `!` or `#` must be escaped with `\` in `sync.world`, inside YAML single quotes, e.g. `world: ['world\[1\]']`. A sub-path such as `world/DIM-1` no longer selects anything (`world` selects top-level directories only); use `sync.extra_patterns` instead;
- `sync.ignore_files` is removed in favour of `sync.ignore_patterns` and `sync.retain_patterns`; the old value is not migrated, **set them by hand**. The files in the old `ignore_files` (such as `carpet.conf` and `pca.conf`) kept the mirror's own copy, which is what `retain_patterns` does now; `session.lock` is in `ignore_patterns` by default, so the mirror's `session.lock` is deleted during a sync;
- `sync.ignore_inexistent_target_path` is removed in favour of [`sync.missing`](./sync.md#missing); the old value is not migrated. The old `true` corresponds to `missing.target: create` (which now makes the last component only); the old `false` skipped a missing target directory, which is `missing.target: skip`, while the new default `refuse` refuses the sync;
- When the paths to synchronize in two targets are the same or one is inside the other, older versions synchronized as usual; now the sync is refused before the mirror is stopped, see [source and target](./sync.md#source-and-target).
