# MirrorMcsmcdR

[![Release](https://img.shields.io/github/v/release/LazyAlienServer/MirrorMcsmcdR?style=flat-square)](https://github.com/LazyAlienServer/MirrorMcsmcdR/releases)
[![Downloads](https://img.shields.io/github/downloads/LazyAlienServer/MirrorMcsmcdR/total?style=flat-square)](https://github.com/LazyAlienServer/MirrorMcsmcdR/releases)
[![License](https://img.shields.io/github/license/LazyAlienServer/MirrorMcsmcdR?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-%3E%3D3.10-3776AB?style=flat-square)](https://www.python.org/)
[![MCDReforged](https://img.shields.io/badge/MCDReforged-%3E%3D2.16.0-blue?style=flat-square)](https://github.com/MCDReforged/MCDReforged)

[中文](./README.md) · English

> The most comprehensive [MCDReforged](https://github.com/Fallen-Breath/MCDReforged) mirror server control plugin! Control mirror servers through multiple methods and synchronize additions and deletions based on hashes.

## Features

- **Multiple control and lifecycle methods**:
  - Control mirror servers through [MCSManager](https://github.com/MCSManager/MCSManager) (`MCSM-v9.9.0` `MCSM-v10.2.1+`)
  - Start and stop mirror servers directly through terminal proxies (`Linux` `Windows`), with the new terminal independent from the parent MCDR process
    - Linux uses `screen` to control the mirror server
    - Windows uses a new command prompt to control the mirror server
  - Start mirror servers as child processes inside MCDR through `subprocess`, controlled through standard input and output
  - Send commands through `!!mirror input <command>`
  - Combine multiple control methods, for example:
    - Start and stop through MCDR, then force-terminate through Linux when the mirror process fails
- **Comprehensive control features**: manage multiple mirror servers, inspect status, start, stop, force-terminate, and synchronize
- **Hash-based file synchronization**: synchronize only files that differ from the source server, improving speed and reducing disk I/O
- **Pre-sync backup**: optionally back up the mirror world with the mirror's own PrimeBackup before every sync; without a successful backup, nothing is synced
- **Highly customizable configuration**: use YAML and write only changed values when configuring multiple mirror servers

> [!NOTE]
> This plugin does not provide server creation or management functionality. Please use it after creating the mirror server and its MCSManager instance.

## Dependencies

| Dependency           | Description                                                                             |
|----------------------|-----------------------------------------------------------------------------------------|
| Python               | `>=3.10`                                                                                |
| Python package       | `xxhash>=3`                                                                             |
| Linux terminal proxy | [`screen`](https://www.gnu.org/software/screen/) when `proxy_type` is `linux` or `null` |
| PrimeBackup          | `>=1.13.0` in the mirror's MCDR, only with [pre-sync backup](./docs/en/backup.md) enabled |

## Upgrading

The new version requires MCDReforged `>=2.16.0`. When upgrading from v1.8.0 or earlier, read the [upgrade notes](./docs/en/upgrade.md) first; some options need to be **set by hand**.

## Commands

The default command prefix is `!!mirror`.

| Command                                 | Description                                             |
|-----------------------------------------|---------------------------------------------------------|
| `!!mirror` / `!!mirror help`            | Display command help                                    |
| `!!mirror status`                       | Get the mirror server status; details go to the sender only |
| `!!mirror start`                        | Start the mirror server                                 |
| `!!mirror stop`                         | Stop the mirror server                                  |
| `!!mirror stop -r`                      | Send the stop command again while `stopping`            |
| `!!mirror kill`                         | Terminate the mirror server                             |
| `!!mirror kill -f`                      | Force-terminate the mirror server (terminal proxies) |
| `!!mirror recover [-a] [pid]`           | Adopt an untracked mirror server; `-a` adopts its terminal too (terminal proxies) |
| `!!mirror sync`                         | Synchronize files                                       |
| `!!mirror confirm`                      | Confirm a pending operation                             |
| `!!mirror reload`                       | Hot-reload the mirror configuration                     |
| `!!mirror history`                      | View synchronization history                            |
| `!!mirror input <command>`              | Send a command through the subprocess proxy             |
| `!!mirror log`                          | View subprocess console-log status                      |
| `!!mirror log enable\|disable\|<count>` | Enable, disable, or limit console-log output            |

## Documentation

- [Quick Start](./docs/en/quickstart.md): configure the first mirror server
- [Configuration reference](./docs/en/configuration.md): every option of the configuration file, and a multi-mirror example
- [Mirror server status and adoption](./docs/en/process.md): what each status means, adopting an untracked mirror server, force kill
- [File synchronization](./docs/en/sync.md): choosing what to sync, handling missing paths, stopping and restarting
- [Pre-sync backup](./docs/en/backup.md): backing up with the mirror's PrimeBackup before a sync
- [Upgrade notes](./docs/en/upgrade.md): upgrading from v1.8.0 or earlier

## Acknowledgements

- Hash comparison idea / [better_backup](https://github.com/z0z0r4/better_backup)
- Configuration file permission configuration idea / [PrimeBackup](https://github.com/TISUnion/PrimeBackup)
- Save world idea / [QuickBackupM](https://github.com/TISUnion/QuickBackupM)
