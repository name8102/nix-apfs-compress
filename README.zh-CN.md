# nix-apfs-compress

[English](README.md) · [候选版与安装包校验](docs/release.md) · [测试与限制](docs/benchmarks.md) · [许可与归属](NOTICE.md)

当前主线是 [macOS 上的 Nix 2.35.6 流式压缩](docs/nix35.md)。Nix daemon 接收 NAR 时分块编码，直接写入 APFS 的原生压缩表示。本地构建在注册前处理新输出。两条路径都会回读并校验逻辑内容，已有 Store 路径无需迁移。读取和执行由 macOS 透明解压。

[上游源码补丁](patches/nix-2.35.6.patch) · [nixpkgs 构建](native/nix35.nix) · [nix-darwin 模块](native/darwin.nix) · [隔离验证](native/validate35.sh)

## 安装、升级和回退

候选版仅在 Apple Silicon、macOS 27.0.1、4 KiB APFS、多用户 Nix 2.35.6+1 上验证。只试用 CLI：在检出目录运行 `nix run . -- doctor` 或 `nix build .#cli`，不切换系统。安装包中的 pyz 需要 Python 3.11+ 和同目录的 apfs-pack，不用于管理员操作。

按[模块示例](README.md#nix-darwin)接入，并用自己的 flake.lock 固定输入。由 0.7 升级时移除手工导入、单独安装 CLI 和重复的去重配置，显式设置 `services.nix-apfs-compress.enable = true;`。模块默认关闭；只替换匹配的 daemon，版本不匹配时保留 CLI 并告警。模块启用不触发全库迁移。升级前保留可用的系统代和原锁文件，先构建再切换，运行 `nix-apfs-compress doctor` 检查两个标志。

回退时禁用模块并重新切换，或恢复上一个可用的系统代。卸载可再移除模块和输入；原先单独设置的去重选项仍有效。APFS 可直接读取已压缩内容，无需解压或删除 `.links`。先完成中断的迁移，不要删除恢复日志。

## 只读分析

`nix-apfs-compress analyze` 默认统计 Store 和已知开发目录，可列出一个或多个互不包含的目录。按设备和 inode 计一次，硬链接归第一个目录，压缩文件不猜测克隆共享比例。`candidate_ceiling_bytes` 是满足基本条件的未压缩文件所占块数上限，不是可释放空间。后续用 `compact` 试压或 `preview` 在隔离 Store 复现，口径见[英文说明](README.md#measurement)。

`nix-apfs-compress compact --profile development` 不需要指定目录。只扫描[明确列出的缓存](nix_apfs_compress/insight.py)，不遍历家目录、源码或项目 target。Cargo registry、Rustup、uv 和 VS Code 扩展允许可重建的可写文件，Go 和 Nix 缓存仅处理只读文件，Go 子目录解锁仍需显式请求。默认冷却 30 天，按当前用户打开的路径跳过忙碌目录；停止相关进程后才能加 `--apply`。活动检查不是排他锁。

## 压缩和去重的顺序

已有 Store 建议先完成更新和 GC，保持自动去重关闭，再执行：

```sh
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --optimise
```

补压建立、校验并交换私有副本；所有任务完成后才通过 daemon 调用 Nix 原生去重。忙碌、错误或仍有待处理任务时不启动去重，重跑同一命令续做。按策略跳过的路径仍可参与 Nix 去重。`--optimise` 不接受 `--limit` 或 `--path`。Nix 输出的是合并文件的逻辑大小，不能与按分配块计算的压缩节省量相加。

迁移完成后，在支持的 nix-darwin 主机上设置 `services.nix-apfs-compress.autoOptimise = true;`。此后[导入和本地构建](docs/nix35.md#随写入去重)会在读取文件时计算 Nix 去重哈希。能完整缓冲的重复文件可跳过编码和数据写入，仍须通过整包校验，无需定时任务。已有的索引副本可能是未压缩表示，不能保证保留所有副本中最小的那份。普通补压不会拆开硬链接。先前已经去重的文件可按下面的方法单独补压。

## 已去重的 Store

先启用匹配的 daemon，再运行 `sudo /run/current-system/sw/bin/nix-apfs-compress repack-links`。默认只处理新版覆盖的 4,097–16,383 字节未压缩文件。`--all-sizes` 会扩大到所有支持的大小，包含可能已经试过的大文件。`--limit N` 限制尝试的索引项数，不限制后续 Nix 全库遍历。

同一份内容只编码一次。工具在私有工作区校验单文件 NAR 哈希和执行位，原子替换 `.links` 索引项，再由 Nix 将已有路径指向新表示。不对共享文件原地写入。重链前需要同时容纳两种表示，`potential_bytes` 只是完成重链后的预计收益。中断后重跑同一命令；没有引用的新索引项也可能被 GC 回收。不要手动清空 `.links`。详见[索引重链](docs/nix35.md#索引重链)。

## Store 之外的长期文件

普通用户运行，不需要 sudo。默认仅读取至少 30 天未修改且没有写权限位的文件，在内存中使用相同编码器估算收益。没有后台任务。估算和正式执行是两个独立命令；已决定执行时无需先估算。

```sh
nix-apfs-compress compact ~/go/pkg/mod
nix-apfs-compress compact --cache ~/.cargo/registry/src
nix-apfs-compress compact --cache ~/.cache/uv/archive-v0
```

- 用 `--min-days N` 选修改时间，`--min-percent N` 设置每个文件最低分配块收益（默认 10%），`--limit N` 限制尝试文件数。`--cache` 允许处理有写权限的文件，只应对已停止写入、可重建的缓存使用。修改时间不等于最后使用时间。
- **只有加 `--apply` 才替换原文件**。只在自己拥有的 4 KiB APFS 目录中使用。跳过跨卷目录、软链接、硬链接、共享块、稀疏文件、非普通权限、特殊元数据、应用包和 `.git`。未计入快照和全部元数据，估算不等于可释放容量。
- `readonly_parent` 计数包含父目录只读的候选。只读估算包含它们，元数据预检和执行默认跳过。对于 Go 模块缓存等可再生内容，可明确加 `--unlock-parents`，以可写目录为起点，只在交换时临时为自己拥有的只读子目录加属主写权限。强制结束或断电可能留下该权限，需检查恢复。
- 正式执行会创建新 inode，保留文件内容、属主、组、权限、创建时间和修改时间。逐文件独立回读核对 SHA-256，复查源文件后原子交换，旧读者仍看到原文件。目录修改时间、inode、ctime 会变化。文件锁是协作式的，不能防住不遵守锁的并发写入。不要处理活跃数据库、同步目录或没有备份的重要数据。

### 估算可落盘的收益

默认估算只看原文件和编码结果，`metadata_checked: false` 表示没有验证新文件能否保留原元数据。需要更准确的结果时，加 `--probe-metadata`。它与 `--apply` 互斥，**会创建并移除空的临时文件、改变所在目录时间，并短暂占用锁**，不改写原文件，不写入压缩数据。按正式流程核对权限、应用锁、ACL、扩展属性和来源标记，已有正收益索引也不能跳过核对。实际块分配和并发变化仍可能带来偏差。已决定执行时直接 `--apply` 即可。

正常情况下，临时文件在所选根目录下的私有工作区内创建，与原文件同卷。已有目录中新建的文件有时带有额外的 `com.apple.macl`。工具不会清除、复制或忽略安全标记；原文件有特殊属性，或新旧来源标记不一致时，保留原件。根不可写时仍可处理可写子目录，在文件所在目录暂存。中断后不要批量删除 `.apfs-compact-*`，工作区里可能留有交换前的原件。

输出中的 `source_metadata` 和 `staging_metadata` 分别是原件、临时文件的元数据排除数；`staging_macl` 是后者的子集。`provenance_mismatch` 表示来源值或有无属性不一致，读取错误另计 `metadata_errors`。`blocked_estimate_bytes` 只计已有收益数据但被临时文件检查拦下的部分，并非另可回收的空间。

### Cargo 构建产物与增量估算

`nix-apfs-compress compact --profile cargo ./target` 只估算标记目录内识别出的 Rust 库和增量文件，两者默认都需静置 7 天。停止构建后显式加 `--apply` 才替换。重复估算可加 `--indexed`：允许写入用户缓存中的 SQLite 索引。需要核对可替换性时另加 `--probe-metadata`。没有后台任务，也不自动去重可写文件。见 [Cargo 策略、性能对照和克隆实验](docs/cargo.md)。

## 单独补压系统 Store

[小文件实测和阈值](docs/inline.md) · [共享编码器](native/apfs-nar.hh) · [原生补压工具](native/backfill.cc)

启用模块即可安装 CLI。旧版定时任务应已停用。不必扫描全库才能处理一个包：

```sh
nix-apfs-compress preview jq-1.8.2
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --path "$store_path"
sudo /run/current-system/sw/bin/nix-apfs-compress backfill --limit 20
```

`preview` 在临时 Store 重新导入普通文件，测量从未压缩状态开始的收益，不是当前包还能释放的空间。实际补压以现有分配块为基准。

不带参数的 `backfill` 扫描全部注册路径，最多并行处理 6 个包。建议先更新和 GC。每个包只创建一份私有克隆，原生工具跳过已压缩文件，逐文件编码一次，按分配块至少节省 10% 才替换克隆里的文件。即使整个包节省不到 10% 也能受益。遇到不支持的硬链接或元数据仍跳过整个路径。协调器检查净收益和元数据，回读比对登记的 NAR 哈希，在锁内原子交换，不修改 Nix 数据库。

恢复日志和进度保存在 `/nix/var/nix/nix-apfs-compress-backfill`。中断后重复命令即可恢复。策略变化后重新检查已处理的包。输出 JSON Lines，节省量按文件分配块计算，不等于容器可用空间增量。退出码 75 表示忙碌待重试，1 表示错误。

开发测试：在 macOS 运行 `python3 build.py && python3 -m unittest discover`。本地预览使用 `dist/nix-apfs-compress.pyz preview jq-1.8.2`，需保留旁边的 apfs-pack。系统补压请使用 Nix 构建的不可变安装。
