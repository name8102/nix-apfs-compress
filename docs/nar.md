# macOS NAR 流式写入实验

[独立 Lix 2.92.0 补丁](../patches/lix-2.92.0.patch) · [独立 Nix 2.28.5 补丁](../patches/nix-2.28.5.patch) · [原始数据](nar-bench.jsonl)

两个补丁共享 [C++ 写入器](../native/apfs-nar.hh)。仅处理 macOS LocalStore::addToStore 中的同步 NAR 恢复。默认关闭，测试时由实际写入 Store 的进程设置 `NIX_APFS_NAR=1`。客户端环境变量不能直接开启另一个进程中的系统 daemon。没有改动 launchd 服务或切换默认 Lix。

## 路径与边界

- Lix 在 archive.cc 的 MyFileHandle 接入，Nix 在 fs-sink.cc 的 RestoreRegularFile 接入。进入恢复前建立线程局部会话，结束后关掉编码。元数据整理只为本次记录的单链接 inode 保留 UF_COMPRESSED。
- APFS 上 16 KiB 至 0x7ff00000 字节的普通文件直接编码。起始大小限制是本次实现选择，上限为 32 位索引留出空间。其他文件预先走普通写入。未覆盖本地构建输出、既有路径、普通 --restore 和 --add。
- 按 64 KiB 送入系统 LZFSE，直接按偏移写资源叉，末尾回填索引和类型 12 的 decmpfs 头，最后设置压缩标志。没有先落盘的普通数据副本。每个活跃写入器持有一块输入、两倍块大小的输出、编码器工作区及每块一个 32 位偏移。另有按压缩文件数增长的 inode 集合。
- **不按收益回退**。编码或写入失败会中止导入。除上游检查，压缩过的路径在注册前额外从文件系统重新序列化 NAR，校验 SHA-256 与字节数。此步骤增加逻辑读取和 CPU 时间。
- 可选 `NIX_APFS_NAR_STATS=1` 报告选中文件数、未压缩大小、有效载荷、索引含头和块数。未实现并行编码或断点续写。

## 单块版本的 Mac 实测

本页数据对应提交 e21f1a8。当前补丁在压缩开启后默认并行处理最多 8 块，详见[并行版实测与复现](nar-parallel.md)。设置 NIX_APFS_NAR_WIDTH=1 可在新版本中使用单块模式。

macOS 27.0.1 (26A434)，Apple Silicon，APFS。四套 release 构建均在 Mac 完成。每次用 /private/tmp 下新建的 local?root 隔离 Store，预先初始化数据库。原版与补丁交替，真实样本每组预热一次后取五次中位数。首次 Nix 试跑与 Lix 编译重叠，已排除，表中采用编译完成后的复测。

样本为 Node 24.20.0、Git 2.54.0、Lix 2.92.0 三个可执行文件加一个小文件及符号链接，仅包含文件本身，未收集依赖闭包。cache 为本地未压缩 file:// 缓存的 nix copy，import 为从管道执行 nix-store --import。计时包含 CLI 启动、压缩及补丁内部回读，外部验证单独执行。箭头左侧为原版，右侧为启用补丁。

| 实现与入口 | 耗时 ms | CPU ms | 峰值物理内存 MiB | 进程逻辑写入 MiB |
|---|---:|---:|---:|---:|
| Lix cache | 240 → 1038 | 226 → 1026 | 6.77 → 7.55 | 71.76 → 40.17 |
| Nix cache | 180 → 978 | 167 → 966 | 7.13 → 7.84 | 71.69 → 40.12 |
| Lix import | 511 → 1309 | 337 → 1134 | 205.97 → 206.78 | 71.73 → 40.21 |
| Nix import | 516 → 1312 | 342 → 1138 | 205.69 → 206.59 | 71.75 → 40.13 |

四组的其余中位数相同。

| 指标 | 原版 MiB | 开启 MiB |
|---|---:|---:|
| 进程磁盘读取 | 0.016 | 0.016 |
| 进程磁盘写入 | 71.309 | 39.629 |
| 普通文件分配量 | 71.219 | 23.031 |
| 根据写入器统计推算的文件内容、头和索引 | 71.212 | 21.917 |

进程数据取自 Darwin proc_pid_rusage V4，内存仅计导入子进程。分配量取普通文件 st_blocks × 512，忽略目录和数据库。文件内容统计不含文件系统元数据和重复写入。热缓存下读盘极少，不能据此推算冷读或 SSD 闪存写入量。进程写入下降约 44.4%，分配量下降约 67.7%。实测每次多用约 0.8 秒。旧 import 入口仍有整份归档缓冲，建议优先评估 cache 入口。

随机样本单次测试中，8 MiB + 1 字节文件始终保留压缩标志，含小文件的分配量从 8.008 增至 9.020 MiB，磁盘写入从 8.098 增至 10.090 MiB。该代价与不回退策略一致。

两套共 68 条成功记录，含预热、关闭开关、空文件、16 KiB 阈值、64 KiB 块边界和不完整尾块。逐次检查 --verify-path、重新导出逐字节相同、文件内容、执行位、符号链接及压缩标志。真实样本另验 Node 签名并运行 --version。额外各做一次损坏缓存测试，修改一个字节后哈希不符，ValidPaths 无记录，恢复后同一 Store 重试成功。未验证断电恢复、生产 daemon 并发、冷缓存、完整闭包或其他系统版本。

## 复现

使用带有 lixPackageSets.lix_2_93 和 nixVersions.nix_2_28 的 nixpkgs 26.05。测试机源码路径为 /nix/store/kfcxqcxb9hcq6x33sg4cmwakbb1ifwg9-source，nix-store -q --hash 为 sha256:09qwbfkvk3jmqlpgis4v1m1fmh7zffi8drybb03mjqa95bynbs99。其他机器需提供兼容的 NIX_PATH。构建脚本校验下载包，复用已解压的源码时须保持目录原样。nar.nix 为 Lix 两组统一适配 lowdown 2.0.4。关闭 AWS、文档和上游测试。构建会向本机 Store 添加依赖和产物，保留 build/nar 下的结果链接，不安装到系统 profile。

```sh
# 项目根目录，macOS，Python 3.11+
sh native/build.sh
python3 native/patches.py   # 从未修改的两棵源码树再生成补丁
cd build/nar
for pkg in lix nix; do
  python3 ../../native/bench.py "$pkg" > "$pkg.jsonl"
  TEST_CORRUPTION=1 python3 ../../native/bench.py "$pkg"
done
cat lix.jsonl nix.jsonl | python3 ../../native/report.py
```

默认样本路径见 bench.py。其他机器可在包名之后传入若干不同文件名的二进制文件路径，使用自选样本会跳过特定 Node 的签名和版本检查。仅对本次生成的本地缓存使用 --no-check-sigs。生产部署前需要另测多用户 daemon，避免后台压缩工具重复处理。
