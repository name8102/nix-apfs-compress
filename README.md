# nix-apfs-compress

当前主线是 [macOS 上的 Nix 2.35.6 流式压缩](docs/nix35.md)。Nix daemon 接收 NAR 时分块编码，直接写入 APFS 的原生压缩表示。本地构建在注册前处理新输出。两条路径都会回读并校验逻辑内容，已有 Store 路径无需迁移。读取和执行由 macOS 透明解压。

[上游源码补丁](patches/nix-2.35.6.patch) · [nixpkgs 构建](native/nix35.nix) · [nix-darwin 模块](native/darwin.nix) · [隔离验证](native/validate35.sh)

## 一次性补压系统 Store

[小文件实测和阈值](docs/inline.md) · [共享编码器](native/apfs-nar.hh) · [原生补压工具](native/backfill.cc)

在 nix-darwin 中用同一份源码导入 `native/darwin.nix`，并将 `(pkgs.callPackage ./native/cli.nix { })` 加入系统包。旧版定时任务应已停用。不必扫描全库才能处理一个包：

```sh
nix-apfs-compress preview jq-1.8.2
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --path "$store_path"
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --limit 20
```

`preview` 在临时 Store 重新导入普通文件，测量从未压缩状态开始的收益，不是当前包还能释放的空间。实际补压以现有分配块为基准。

不带参数的 `backfill` 扫描全部注册路径，最多并行处理 6 个包。建议先更新和 GC。每个包只创建一份私有克隆，原生工具跳过已压缩文件，逐文件编码一次，按分配块至少节省 10% 才替换克隆里的文件。即使整个包节省不到 10% 也能受益。遇到不支持的硬链接或元数据仍跳过整个路径。协调器检查净收益和元数据，回读比对登记的 NAR 哈希，在锁内原子交换，不修改 Nix 数据库。

恢复日志和进度保存在 `/nix/var/nix/nix-apfs-compress-backfill`。中断后重复命令即可恢复。策略变化后重新检查已处理的包。输出 JSON Lines，节省量按文件分配块计算，不等于容器可用空间增量。退出码 75 表示忙碌待重试，1 表示错误。

开发测试：在 macOS 运行 `python3 build.py && python3 -m unittest discover`。本地预览使用 `dist/nix-apfs-compress.pyz preview jq`，需保留旁边的 apfs-pack。系统补压请使用 Nix 构建的不可变安装。
