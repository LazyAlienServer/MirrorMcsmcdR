# MirrorMcsmcdR

[![Release](https://img.shields.io/github/v/release/LazyAlienServer/MirrorMcsmcdR?style=flat-square)](https://github.com/LazyAlienServer/MirrorMcsmcdR/releases)
[![Downloads](https://img.shields.io/github/downloads/LazyAlienServer/MirrorMcsmcdR/total?style=flat-square)](https://github.com/LazyAlienServer/MirrorMcsmcdR/releases)
[![License](https://img.shields.io/github/license/LazyAlienServer/MirrorMcsmcdR?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-%3E%3D3.10-3776AB?style=flat-square)](https://www.python.org/)
[![MCDReforged](https://img.shields.io/badge/MCDReforged-%3E%3D2.16.0-blue?style=flat-square)](https://github.com/MCDReforged/MCDReforged)

中文 · [English](./README_en.md)

> 最全面的 [MCDReforged](https://github.com/Fallen-Breath/MCDReforged) 镜像服控制插件！通过多种方式控制镜像服，并使用基于哈希的增删同步。

## 特性

- **多种方式控制与启停**：
  - 支持通过[MCSManager](https://github.com/MCSManager/MCSManager)控制镜像服（`MCSM-v9.9.0` `MCSM-v10.2.1+`）
  - 支持直接通过终端启动与停止镜像服（`Linux` `Windows`），并且新终端与父MCDR进程互不干扰，便于运维管理
    - Linux 通过`screen`控制镜像服
    - Windows 通过新命令行终端控制镜像服
  - 支持通过`subprocess`在MCDR进程内启动镜像服子进程，并通过标准输入输出控制镜像服
  - 支持通过`!!mirror input <command>`向镜像服发送指令
  - 支持多种控制方式的组合使用，例如：
    - 通过 MCDR 启动与停止镜像服，当镜像服进程异常时，通过 Linux 强制终止镜像服
- **完善的控制功能**：完善的**多镜像服**控制操作，获取运行状态/启动/停止/强制终止/同步操作
- **基于哈希的文件同步**：基于哈希的文件同步，只同步镜像服与源服务端不同的文件，提升速度并减少磁盘IO
- **同步前备份**：可选在每次同步前用镜像服自己的 PrimeBackup 备份镜像服世界，没有成功的备份就不同步
- **高度可自定义的配置文件**：使用YAML格式，提供高可自定义的、配置友好配置文件，多个镜像服配置时只需要书写变化的值

> [!NOTE]
> 本插件不提供服务端创建/管理功能，请在镜像服创建完成并创建对应的MCSManager实例后再使用本插件。

## 依赖

| 依赖                | 说明                                                                                      |
|---------------------|-------------------------------------------------------------------------------------------|
| Python              | `>=3.10`                                                                                  | 
| Python 包           | `xxhash>=3`                                                                               |
| Linux terminal 代理 | `proxy_type` 为 `linux` 或 `null` 时需要 [`screen`](https://www.gnu.org/software/screen/) |
| PrimeBackup         | 镜像服 MCDR 中需要 `>=1.13.0`，仅在启用[同步前备份](./docs/zh/backup.md)时需要                    |

## 升级

新版本要求 MCDReforged `>=2.16.0`。从 v1.8.0 及更早版本升级时，请先阅读[升级须知](./docs/zh/upgrade.md)，部分配置项需要**手动修改**。

## 指令

默认指令前缀为 `!!mirror`。

| 指令                                    | 说明                                                                   |
|-----------------------------------------|------------------------------------------------------------------------|
| `!!mirror` / `!!mirror help`            | 显示指令帮助                                                           |
| `!!mirror status`                       | 查看镜像服状态，完整详情只发给执行者                                   |
| `!!mirror start`                        | 启动镜像服                                                             |
| `!!mirror stop`                         | 停止镜像服                                                             |
| `!!mirror stop -r`                      | `正在停止`时重新发送停止指令                                           |
| `!!mirror kill`                         | 终止镜像服                                                             |
| `!!mirror kill -f`                      | 强制终止镜像服（仅 terminal 代理）                                     |
| `!!mirror recover [-a] [pid]`           | 接管未跟踪的镜像服，使用`-a`将连同所在终端一起接管（仅 terminal 代理） |
| `!!mirror sync`                         | 同步文件                                                               |
| `!!mirror confirm`                      | 确认待执行操作                                                         |
| `!!mirror reload`                       | 热重载镜像服配置                                                       |
| `!!mirror history`                      | 查看同步历史                                                           |
| `!!mirror input <command>`              | 通过 subprocess 代理发送指令                                           |
| `!!mirror log`                          | 查看 subprocess 控制台日志状态                                         |
| `!!mirror log enable\|disable\|<count>` | 启用、禁用或限制控制台日志输出                                         |

## 文档

- [快速开始](./docs/zh/quickstart.md)：配置第一个镜像服
- [配置参考](./docs/zh/configuration.md)：配置文件的全部配置项和多镜像服示例
- [镜像服状态与接管](./docs/zh/process.md)：状态的含义、接管未跟踪的镜像服、强制终止
- [文件同步](./docs/zh/sync.md)：选择同步的内容、缺失内容的处理、停服与重启
- [同步前备份](./docs/zh/backup.md)：同步前用镜像服的 PrimeBackup 备份
- [升级须知](./docs/zh/upgrade.md)：从 v1.8.0 及更早版本升级

## 致谢

- 哈希比对思路 / [better_backup](https://github.com/z0z0r4/better_backup)
- 配置文件权限配置思路 / [PrimeBackup](https://github.com/TISUnion/PrimeBackup)
- 保存世界思路 / [QuickBackupM](https://github.com/TISUnion/QuickBackupM)
