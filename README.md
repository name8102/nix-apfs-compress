# nix-apfs-compress

当前主线是 [macOS 上的 Nix 2.35.6 流式压缩](docs/nix35.md)。Nix daemon 接收 NAR 时分块编码，直接写入 APFS 的原生压缩表示。本地构建在注册前处理新输出。两条路径都会回读并校验逻辑内容，已有 Store 路径无需迁移。读取和执行由 macOS 透明解压。

[上游源码补丁](patches/nix-2.35.6.patch) · [nixpkgs 构建](native/nix35.nix) · [nix-darwin 模块](native/darwin.nix) · [隔离验证](native/validate35.sh)

## 一次性补压系统 Store

先更新、切换系统并完成 GC。旧版 `local.lix-apfs` 应已停用并卸载；不需要删除其恢复记录。构建后从不可变 Store 路径执行：

```sh
python3 build.py
app=$(nix store add-file dist/nix-apfs-compress.pyz)
sudo /usr/bin/python3 -I -S "$app" backfill
```

可加 `--limit 20` 试跑。每次扫描现有注册路径，按路径身份续跑，状态和事务日志独立保存在 `/nix/var/nix/nix-apfs-compress-backfill`。中断后重复命令即可恢复。输出为 JSON Lines；退出码 75 表示有忙碌路径待重试，1 表示错误。最后的统计是当前登记路径的累计结果，节省量按文件分配块计算，不等于 APFS 容器可用空间增量。

仅处理有至少 16 KiB 候选文件的包。最多同时处理 6 个路径，各自保留独立的暂存目录和恢复日志。对私有克隆只压缩一次，校验元数据，按整个路径的分配块计算收益。节省至少 10% 的副本才会回读，与 Nix 登记的 NAR 哈希比对，通过后在锁内直接原子交换。目录占用检查和 NAR 哈希按批调用，发现占用时逐包复查。跳过部分压缩、硬链接或元数据不受支持的路径。不修改 Nix 数据库，不安装后台任务。新增内容由 daemon 负责。

普通用户可用 `python3 -m nix_apfs_compress plan` 查看路径，或用 `preview` 在临时副本试压。私有 Store 的测试命令见 `python3 -m nix_apfs_compress --help`。
