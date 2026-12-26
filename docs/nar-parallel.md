# NAR 并行压缩与合并写入

本轮在 Apple M4 Pro、macOS 27.0.1 上重新编译 Lix 2.92.0 和 Nix 2.28.5。继续使用[首次实验](nar.md)的三份二进制文件、隔离 local?root 和 Darwin 进程计数器。[原始记录](nar-parallel.jsonl)包含预热和对照组。

## 行为

补丁默认关闭。实际写 Store 的进程设置 `NIX_APFS_NAR=1` 后，`NIX_APFS_NAR_WIDTH` 默认 8，可选 1 至 8。无效值在开始编码时抛错。宽度为每批最大块数，系统通过 dispatch_apply_f 调度，实际同时使用的核心数由系统决定。限制作用于每个写入器，多路导入时内存和调度压力会累加。

写入器每次最多接收 512 KiB，每个 64 KiB 块有独立输入、输出和编码工作区。末批允许不满。并行调用同步返回后，由导入线程按顺序整理压缩块，保留原有分块偏移索引，每批只写一次资源叉。编码线程不访问文件描述符或导入会话。无需收益判断，仍执行注册前回读。未处理本地构建产物，未调整生产 daemon 或 launchd。

## 性能

原版 base 无压缩，w1 是同一补丁设为单块，w4 为四块，apfs 为默认八块。每组一次预热、五次计时，顺序轮换，表中为中位数。比较同时包含并行编码和合并写入的效果，未分别测量两项优化的独立贡献。

| cache 入口 | Lix 耗时 ms | Nix 耗时 ms | Lix / Nix 峰值 MiB | 进程磁盘写入 MiB | 文件分配 MiB |
|---|---:|---:|---:|---:|---:|
| base | 242 | 172 | 6.80 / 7.13 | 71.309 | 71.219 |
| w1 | 1039 | 971 | 7.56 / 7.83 | 39.629 | 23.031 |
| w4 | 540 | 474 | 10.20 / 10.47 | 25.969 | 22.273 |
| apfs | 455 | 387 | 13.52 / 13.77 | 23.535 | 22.281 |

从单块变为八块，Lix 与 Nix 的耗时分别降低 56.2% 和 60.1%。实际 CPU 时间分别为 1027 → 1021 ms 和 959 → 956 ms。相对未压缩原版，八块模式增加约 0.21 秒，进程磁盘写入减少约 67%，分配量减少约 69%。热缓存下磁盘读取 0.016–0.020 MiB。编码载荷和索引长度在各宽度下相同，分配量、写入量仍有差异。

旧 import 入口从原版到单块再到八块，Lix 为 518 → 1316 → 730 ms，Nix 为 528 → 1317 → 740 ms。八块时峰值仍在 207 MiB 左右，旧入口的归档缓存仍占主导。

8 MiB 随机数据加小文件的单次对照中，原版、单块、八块分别分配 8.008、9.020、8.098 MiB，八块保留压缩标志，进程写入 8.363 MiB，高于原版的 8.098 MiB。

## 验证范围

- 116 条记录包含两套程序的缓存复制、旧式导入、随机数据、边界值和关闭开关对照。相同样本的导出哈希与路径一致，所有压缩组的块数、载荷及索引长度一致。
- 独立写入器在 AddressSanitizer 和 UndefinedBehaviorSanitizer 下通过 96 次往返。遍历宽度 1–8，输入采用随机碎片，覆盖第一、第二个批次边界及前后一个字节，每个长度分别使用重复数据和随机数据。
- 两套实现分别在隔离 Store 的目标文件已有分配块、逻辑大小仍为零且未设置压缩标志时终止测试子进程。确认残留数据未登记为有效路径，随后对同一路径完整重试，核对压缩标志、--verify-path 和逐字节导出。两套都通过损坏缓存拒绝及修复后重试。进程中断测试无法验证断电时的数据持久性。
- 未实测多个生产 daemon 请求并发时的总内存、真实网络下载、冷缓存或整套依赖闭包。磁盘计数是导入进程归因，分配量按普通文件 st_blocks 计算。

## 复现

先按[构建说明](nar.md)运行 `sh native/build.sh`，然后在项目根目录执行以下命令。此次实验为保留上轮构建链接，使用 *-parallel 结果链接和 `PATCHED_BUILD=parallel`。默认脚本使用 *-apfs 链接。请使用正常开启断言的 Python 和 C++ 构建。

```sh
cd build/nar
clang++ -std=c++20 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all \
  ../../native/check-writer.cc -lcompression -lz -o check-writer
./check-writer
for p in lix nix; do
  TEST_INTERRUPT=1 python3 ../../native/bench.py "$p"
  TEST_CORRUPTION=1 python3 ../../native/bench.py "$p"
  COMPARE_WIDTHS=1 python3 ../../native/bench.py "$p" > "$p-widths.jsonl"
done
cat lix-widths.jsonl nix-widths.jsonl | python3 ../../native/check-results.py
cat lix-widths.jsonl nix-widths.jsonl | python3 ../../native/report.py
```
