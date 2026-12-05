# Pre-sync backup

```yaml
sync:
  backup:
    enable: false
    timeout: 600
    confirm_on_warning: true
```

A sync overwrites the mirror world and deletes the files that only exist in the mirror; there is no undo. With `backup.enable: true`, every `!!mirror sync` first makes a backup with the **mirror's own** [PrimeBackup](https://github.com/TISUnion/PrimeBackup): its plugin file, its storage and its settings, exactly as the mirror admin configured them.

Two rules apply:
- **No backup, no sync.** If the backup cannot be made or fails, the plugin refuses the sync and copies nothing. To sync without a backup, set `enable` to `false` and run `!!mirror reload`.
- **The backup is as complete as the mirror's PrimeBackup settings make it.** They are expected to be equivalent to the sync settings. Where they are not, the plugin shows [warnings](#warnings) and by default asks for confirmation (see `confirm_on_warning`), then backs up with the settings as they are. Whoever confirms accepts that part of what the sync overwrites is not in the backup.

## Configuration

**enable** `bool`
- Whether every sync is preceded by a backup. Off by default; while it is `false` nothing of the mirror's PrimeBackup is read.
- The mirror's PrimeBackup is looked for in [`root_path`](./configuration.md#root_path-and-is_mcdr). Paths read from the mirror's files (`plugin_directories`, `working_directory`, PrimeBackup's `storage_root` and `source_root`) are relative to `root_path`, as they are for the mirror's MCDR.
- With `is_mcdr` set to `false` there is no pre-sync backup: a plain server has no MCDR, so no PrimeBackup of its own. Turning `enable` on then refuses every sync and warns in the console on load; turn it off.

**timeout** `int`
- Seconds a backup may take. A backup that takes longer is killed and the plugin refuses the sync.

**confirm_on_warning** `bool`
- Whether a sync has to be confirmed when a [warning](#warnings) applies, even if `command.action.sync.require_confirm` is `false`. Defaults to `true`. With `false` the warning is still shown, and whether the sync is confirmed follows `require_confirm` alone.

## Prerequisites

- The mirror runs under MCDR, with PrimeBackup `>=1.13.0` in one of its `plugin_directories`. Exactly one PrimeBackup must be there (packed `.pyz`/`.mcdr`, directory or linked directory plugin; `.disabled` ones do not count).
- The mirror's PrimeBackup has been loaded at least once, so that its config `config/prime_backup/config.json` and its database `prime_backup.db` in `storage_root` exist.
- The plugin runs PrimeBackup with the Python interpreter that runs this MCDR, so PrimeBackup's Python dependencies (see its `requirements.txt`) must be installed for it.

When the plugin loads and on `!!mirror reload`, it checks the prerequisites above and the warnings below, and writes the results to the console. This is diagnostics only: it blocks nothing, and every sync checks again.

## What a sync does

1. When `!!mirror sync` is entered, the plugin locates the mirror's PrimeBackup, and refuses the sync at once if the plugin, its config or its database is missing. If there are warnings and `confirm_on_warning` is `true`, the sync has to be confirmed.
2. Once the mirror server has stopped and its MCDR has exited, the plugin makes the backup with the mirror's settings, with comment `MirrorMcsmcdR pre-sync by <operator>`. If the backup fails, the plugin refuses the sync, writes the last lines of PrimeBackup's output to the MCDR console, and records the sync as failed.
3. After a successful backup, the plugin broadcasts the backup id and starts copying. With `ensure_server_closed: true`, if the mirror server was started again after the backup, the plugin refuses the sync.

`!!mirror history` shows the backup id of each sync, also of a sync that failed after its backup.

The checks and warnings of the pre-sync backup cover only what the sync overwrites: the existing target directories, and the worlds and paths synchronized into them. A target directory that `missing.target: create` makes is not considered. If none of those targets holds anything to be synchronized yet, there is nothing to lose: the plugin skips the backup and syncs. The backup itself still follows the mirror's PrimeBackup settings.

## Warnings

When `!!mirror sync` is entered, the plugin compares the mirror's PrimeBackup config with the sync config. In game only the number of differences is shown; the details contain paths and go to the MCDR console only.

| PrimeBackup setting | Warning when |
|---|---|
| `backup.source_root`, or the mirror's `working_directory` when `backup.source_root_use_mcdr_working_directory` is `true` | It is not an existing `sync.target`, or there are further existing `sync.target` directories besides it |
| `backup.targets` | It does not match the top-level name of a world `sync.world` selects or of a path `sync.extra_patterns` selects |
| `backup.ignore_patterns`, `backup.ignored_files` | They contain a pattern that is in neither `sync.ignore_patterns` nor `sync.retain_patterns` |
| `backup.retain_patterns` | It contains a pattern that is in neither `sync.ignore_patterns` nor `sync.retain_patterns` |
| `backup.reuse_stat_unchanged_file` | It is `true`: files with unchanged size and time are not read |
| `backup.creation_skip_missing_file` | It is `true`: files that disappear during the backup are skipped |
| `storage_root` | It is inside a synchronized path: the sync deletes the files only the mirror has, the backup among them |

With the defaults of both plugins there is no warning. Patterns are compared as strings: patterns spelt differently that match the same (such as `session.lock` and `/session.lock`) are warned about as well.

When the sync's `ignore_patterns` or `retain_patterns` hold patterns starting with `!`, they may bring files that PrimeBackup excludes into the sync, even if the pattern strings are the same as PrimeBackup's. The plugin finds such paths in the target and gives a warning; the paths with their patterns go to the console. Without patterns starting with `!`, this check is skipped.

## Restoring

- Pre-sync backups are regular backups of the mirror's PrimeBackup, without tags, with creator `prime_backup:cli`; only the comment identifies them.
- To restore one, use the mirror's PrimeBackup with the id from the sync message or `!!mirror history`: `!!pb back <id>` on the mirror. It restores into `restore.destination_root` when that is configured, otherwise into its source root.
- Old pre-sync backups are pruned by the mirror's PrimeBackup prune settings; this plugin deletes nothing.

## Known limits

- With `ensure_server_closed: false` the plugin does not check whether the mirror is running, and the mirror's PrimeBackup plugin may work on the same storage during the backup. A mirror this plugin did not start may be taken for stopped, with the same result (see [Untracked mirror servers](./process.md#untracked-mirror-servers)).
- The warnings are checked when the command is entered. A config changed between that and the confirmation is not warned about again.
- A sync whose content is identical still creates a backup (deduplicated by PrimeBackup, but one more entry in its list).
- The plugin trusts what PrimeBackup reported; it does not verify that the backup can be restored.
- When PrimeBackup lacks some Python dependencies, the check on load may not notice; the first backup then fails, and the plugin refuses the sync.
- A backup killed by the timeout may leave orphan files in PrimeBackup's storage; the plugin does not clean them up.
