# nix-apfs-compress

**让 Mac 上的 `/nix/store` 少占磁盘空间。** Nix 安装软件包时用 APFS 原生压缩写入，macOS 在读取文件或运行程序时自动解压。原来的路径和命令照常使用，不需要定时扫描。

**实测少占 69.7% 的空间。** 我们用 [jq、ripgrep、Nix 及其依赖](docs/benchmarks.md#rc4-results) 做了对比：同样的 61 个 Store 路径，磁盘占用从 130.0 MiB 降至 39.4 MiB。从本地缓存导入这批包多花了 0.39 秒（0.49 → 0.88 秒），三个工具的热启动耗时中位数与原版相差都不到 0.1 毫秒。

[English](README.md) · [实现原理](docs/nix35.md) · [性能实测](docs/benchmarks.md) · [操作指南](docs/usage.zh-CN.md)

## APFS Compact 图形界面

**[下载 APFS Compact 0.5.2 预发布版](https://github.com/name8102/nix-apfs-compress/releases/tag/apfs-compact-v0.5.2)** · [安装、使用与恢复](desktop/README.zh-CN.md)

> 已在 macOS 27.0.1 验证，macOS 15 兼容性待确认。建议先导出副本测试。

查看应用和目录已经节省的空间，批量压缩，更新后再复查还保留了多少收益。适用于 **Apple 芯片 Mac、macOS 14.4 及以上**，简体中文界面，不需要 Nix。

下载包采用临时签名，未经 Apple 公证，也可[从源码构建](desktop/README.zh-CN.md#本机构建)。符合条件的自有应用会原位替换，原件移入废纸篓。下载包不含管理员工具，root 所有的应用仅可导出副本。图形界面对 Nix Store 只做分析，下面的操作使用独立的 Nix 工具。

## 先试压一个包

下面两行会构建命令行工具，再用它试压自身的临时副本。不用克隆仓库、不用 sudo，也不用切换系统。

```sh
pkg=$(nix build github:name8102/nix-apfs-compress --no-link --print-out-paths)
"$pkg/bin/nix-apfs-compress" preview "$pkg"
```

看最后一行的 `saved_bytes`（节省的字节数）和 `verified`（校验是否通过）。把最后的 `"$pkg"` 换成另一个已安装包的完整 Store 路径，就能试压自己的包。结果以未压缩副本为基准，不改动原包。

## nix-darwin

**1. 添加输入。** 在主机的 `flake.nix` 中加入：

```nix
inputs.nix-apfs-compress.url = "github:name8102/nix-apfs-compress";
```

**2. 启用自动压缩。** 将下面两项加入现有 `darwinSystem` 的 `modules` 列表。如果还没有绑定 `inputs`，可用 `outputs = inputs@{ ... }:` 接收全部输入。已有 `nix.package` 设置时，直接修改原来的那一行。

```nix
modules = [
  # 保留原有模块。
  inputs.nix-apfs-compress.darwinModules.default
  ({ pkgs, ... }: {
    nix.package = pkgs.nixVersions.nix_2_35;
    services.nix-apfs-compress.enable = true;
  })
];
```

**3. 切换并验证。** 将 `HOST` 换成你的 Darwin 配置名。模块会替换系统的 Nix daemon，切换前保留一个可回退的系统代。

```sh
darwin-rebuild switch --sudo --flake .#HOST
nix-apfs-compress doctor
```

确认输出的 `flags` 中，`NIX_APFS_NAR` 和 `NIX_APFS_RELINK` 都为 `true`。模块适配 nixpkgs 官方 Nix 2.35.x；遇到不兼容的 daemon 配置时只安装命令行工具，并给出警告。

**以后安装的新包会自动压缩。** 从缓存下载的包边解包边压缩，本地构建的包则在构建结束后压缩。两者都会在注册前回读并校验内容。启用模块不会改写已安装的包。

## 已经装了很多包？

先用 `nix-apfs-compress analyze /nix/store` 只读查看当前占用。想给旧包补压，再把内容相同的文件合并为硬链接，可通过系统安装的工具执行一次：

```sh
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --optimise
```

想先小批量补压，把 `--optimise` 换成 `--limit 20`。如果以后安装新包也要自动去重，再设置 `services.nix-apfs-compress.autoOptimise = true;` 并重新切换系统。已有硬链接的处理方式见[存量压缩与去重](docs/usage.zh-CN.md#已去重的-store)。

## 开发缓存也能压缩

这台 Mac 上的开发缓存和编译产物压缩后少占了 **23.09 GiB（58.7%）**。其中 18.59 GiB 来自 Rust 项目的 `target` 目录，原有的依赖和增量编译缓存都能保留。

| 参与压缩的文件 | 压缩前（GiB） | 压缩后（GiB） | 节省（GiB） | 节省比例 |
| --- | ---: | ---: | ---: | ---: |
| Rust 编译产物及增量缓存 | 32.44 | 13.85 | 18.59 | 57.3% |
| Rustup 工具链 | 3.04 | 1.08 | 1.96 | 64.5% |
| Go 模块缓存 | 1.77 | 0.65 | 1.11 | 63.1% |
| Cargo 依赖源码 | 1.26 | 0.36 | 0.90 | 71.1% |
| uv 缓存及 Python 环境 | 0.82 | 0.29 | 0.53 | 64.9% |
| **合计** | **39.33** | **16.24** | **23.09** | **58.7%** |

数据来自[实际补压记录](docs/benchmarks.md#development-caches)。节省比例按参与试压的文件原先占用的空间计算，不是整个目录的缩减比例。

第一条命令估算常用开发缓存的收益，第二条单独估算一个 Rust 项目的编译产物：

```sh
nix-apfs-compress compact --profile development
nix-apfs-compress compact --profile cargo ./target
```

停止相关程序后，加上 `--apply` 才会替换文件。详见[缓存选择与操作说明](docs/usage.zh-CN.md#store-之外的长期文件)和 [Cargo 编译耗时对比](docs/cargo.md#实际构建)。

[升级和回退](docs/usage.zh-CN.md#升级和回退) · [安全与恢复](SECURITY.md) · [参与开发](CONTRIBUTING.md) · [MIT 与 Nix 上游许可](NOTICE.md)

*开发环境：Apple M4 Pro，macOS 27.0.1，4 KiB APFS，多用户 Nix 2.35.6+1，启用 Flakes 和 nix-darwin。*
