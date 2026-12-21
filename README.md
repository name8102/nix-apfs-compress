# lix-apfs

当前主线是 [macOS 上的 Nix 2.35.6 流式压缩](docs/nix35.md)。Nix daemon 接收 NAR 时分块编码，直接写入 APFS 的原生压缩表示。本地构建在注册前处理新输出。两条路径都会回读并校验逻辑内容，已有 Store 路径无需迁移。读取和执行由 macOS 透明解压。

[上游源码补丁](patches/nix-2.35.6.patch) · [nixpkgs 构建](native/nix35.nix) · [nix-darwin 模块](native/darwin.nix) · [隔离验证](native/validate35.sh)

## 旧版独立服务

下面保留无需重编译 daemon 的独立工具说明。它用系统自带的 `ditto` 压缩副本，核对 NAR 哈希和元数据后用 APFS 原子交换。新 daemon 上线后建议停用这项定时任务，避免同一包经历两套处理流程。

**v0.2.0 增加多用户系统服务。** 普通命令仍只能写用户私有的隔离 Store。只有单独安装、通过本机管理员认证的系统 LaunchDaemon 才能处理生产 Store。它只处理部署后首次出现的路径，不会回扫安装时的已有包。

**实验性源码补丁** 见 [Lix 2.92.0 与 Nix 2.28.5 的 NAR 并行压缩与实测](docs/nar-parallel.md)。这两份旧补丁仅供对照。其并行编码依赖 libdispatch，在 macOS 上由 daemon 派生的工作进程中存在崩溃风险。2.35.6 使用独立的有界线程池。

### 服务状态

```sh
cd ~/Documents/Project/lix-apfs
./dist/lix-apfs.pyz status
/bin/launchctl print system/local.lix-apfs
```

这是按批次启动的系统任务，默认每 60 秒运行一次。空闲时进程会退出。检查上次退出码以及状态报告中的时间、起点和任务计数。详情见 [生产部署和停用](docs/production.md)。未安装时可以直接使用下面的隔离预览。

### 快速试用

在 Mac 项目目录运行。需要 Python 3.11+（系统服务固定使用已单独测试的 Apple CLT Python 3.9）、APFS 和已有 Lix，工具从 `/nix/var/nix/profiles/default/bin` 调用 `nix-store` 和 `nix-hash`。不需要第三方 Python 包。

```sh
cd ~/Documents/Project/lix-apfs
python3 build.py
./dist/lix-apfs.pyz plan --match lix- --limit 5
./dist/lix-apfs.pyz preview lix-2.92.0
```

也可用 `python3 -m lix_apfs` 代替单文件程序。若 PATH 中的 python3 版本较旧，可用 `/opt/homebrew/bin/python3 dist/lix-apfs.pyz`。

`plan` 只读列出注册路径。这里的 nar_bytes 是序列化大小。预览时可传一个或多个完整 Store 路径，或传精确包名。短名相同时选 ID 最大的一项。程序会在 `/private/tmp` 创建独立 Store，将样本注册到其中，核对副本和原始登记的 NAR 哈希，压缩后执行 Lix 校验并清理。每行输出一个 JSON 对象。实际系统 Store 的可用空间不会因预览而增加。

### 只处理新增路径

以下命令创建独立的用户级 Store。在第一个终端运行，保留输出的 ROOT 路径。

```sh
cd ~/Documents/Project/lix-apfs
ROOT="$(mktemp -d /private/tmp/lix-apfs-demo.XXXXXXXX)"
printf '%s\n' "$ROOT"
NIX_CONF_DIR="$ROOT" NIX_USER_CONF_FILES=/dev/null NIX_CONFIG='build-users-group =' \
  /nix/var/nix/profiles/default/bin/nix-store --store "local?root=$ROOT" --init
./dist/lix-apfs.pyz watch --root "$ROOT" --new-only
```

第二个终端中将 ROOT 设置为上一步输出的路径。只对这个隔离 Store 添加测试包。

```sh
ROOT=/private/tmp/lix-apfs-demo.替换为实际后缀
test -d "$ROOT/nix/store" && \
NIX_CONF_DIR="$ROOT" NIX_USER_CONF_FILES=/dev/null NIX_CONFIG='build-users-group =' \
  /nix/var/nix/profiles/default/bin/nix-store --store "local?root=$ROOT" --add \
  /nix/var/nix/profiles/default/bin/nix
```

前台用 Ctrl+C 停止。上述手动创建的 ROOT 会保留，便于再运行和检查。自动清理的示例见 `preview` 和 `python3 -m unittest -v tests.test_cli`。

| 命令 | 行为 |
|---|---|
| `watch --root "$ROOT" --new-only` | 第一次启动时持久化当前最大 ID，后续补处理停机期间新增的路径。按 Ctrl+C 退出。 |
| `run --root "$ROOT" --limit 10` | 对账并处理一批。若未设起点，首次会将隔离 Store 中的已有包纳入队列。 |
| `recover --root "$ROOT"` | 读取中断日志并核对实际注册状态、目录身份和哈希。run / watch 启动时自动执行。 |

首次选择的 `--new-only` 起点在重启后仍然生效。已有完整处理记录的工作区不能直接改成首次基线模式。默认只考虑至少有一个未压缩普通文件达到 4096 字节的包，要求整个包节省至少 10%。可用 `--min-file` 和 `--min-percent` 调整。单个文件是否压缩由 ditto 决定。硬链接、特殊标志、部分压缩、可写文件等会导致跳过整个路径。

`watch` 用 kqueue 唤醒，默认 15 秒补查新增 ID，900 秒对账一次，识别保留 ID 但 inode 改变的修复。失败任务退避并让其他任务先运行。一次性运行返回 0 表示完成，75 表示有任务被延后，1 表示发生错误。交互式 run / watch / recover 命令要求提供私有隔离根，拒绝系统根和 root 身份。

### 验证与代码

```sh
python3 -B -m unittest discover -v
```

macOS 全套测试使用 Lix 以及 Store 中已有的 Bash、zstd。Linux 可运行通用测试，macOS 专项自动跳过。项目源码见 [事务引擎](lix_apfs/engine.py)、[APFS 操作](lix_apfs/apfs.py)、[增量状态](lix_apfs/state.py) 和 [Lix 适配](lix_apfs/store.py)。

[实测数据与边界](docs/validation.md) · [逐包结果](docs/benchmark.jsonl)
