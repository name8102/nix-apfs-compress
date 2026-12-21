# macOS 多用户服务 · v0.2.0

> 本页记录旧版独立服务的部署历史。任务名 `local.lix-apfs` 不代表当前系统使用 Lix。当前 Nix 2.35.6 的构建、验证和切换说明见 [Nix 流式压缩](nix35.md)。

## 历史部署实例

2026-12-21 在 M4 Pro、macOS 27.0.1、Lix 2.92.0 完成部署与真实触发验证。系统任务标签为 `system/local.lix-apfs`，部署基线 ID 为 582365，原有路径 130,016 条。启动时和每 60 秒运行一次，空闲时退出，不要求用户登录。普通用户与其他 Lix 用户的新增包都通过系统 Store 的注册记录发现。

| 位置 | 用途 |
|---|---|
| `/Library/LaunchDaemons/local.lix-apfs.plist` | root:wheel 0644 的系统任务 |
| `/Library/PrivilegedHelperTools/local.lix-apfs/lix-apfs.pyz` | 独立的 root:wheel 0644 代码副本 |
| `/Library/PrivilegedHelperTools/local.lix-apfs/status.json` | 不含包名的可读汇总 |
| `/nix/var/nix/lix-apfs/` | root 专用 0700，存放登记基线、队列、恢复记录、暂存副本及延迟清理目录 |

发布包 SHA-256 为 `7e07c4eb1204790a3ad5ee7ee689de4b6ca42ccff3adf647a77c6266771b5128`。系统任务使用 Apple Command Line Tools 的固定 Python 路径和 `-I -S -B`。用户目录内的代码更新不会自动替换系统服务。没有更改 Lix 配置、sudoers 或安装第三方依赖。

## 检查运行状态

```sh
cd ~/Documents/Project/lix-apfs
python3 -B verify_service.py
./dist/lix-apfs.pyz status
/bin/launchctl print system/local.lix-apfs
```

运行结果里的 `status`、`time` 和 `processed` 表示上次任务的健康状态、Unix 完成时间和本批事件数。正常空闲时能看到 `state = not running`、`last exit code = 0`。休眠唤醒后，等下一个周期再看。状态中的 jobs 反映队列记录的分配空间差，已删除项在下一次完整对账后消失，不能用它推算实时可用空间。检查最近处理错误时，管理员可只读查看本机私有状态中的 last_events。

```sh
sudo /usr/bin/sqlite3 -readonly /nix/var/nix/lix-apfs/state.sqlite "SELECT value FROM settings WHERE key='last_events'"
```

## 处理边界

- 安装时在同一个只读 SQLite 事务内登记序列上界和全部原有路径。ID 不大于上界或名称在原有清单中的路径均不处理，即使删除后再安装同一路径也会排除。登记缺失、数据库身份变化或记录不匹配会阻止写入。
- 每批至多 16 个任务，处理完单个任务后若耗时已超过 40 秒则让下一批继续。每 15 分钟对新路径再核对一次，覆盖保留 ID 的修复。锁争用时退避，压缩和哈希校验在锁外执行。
- 只处理 root 所有、组为 wheel 或 nixbld 的规范对象，保持每个成员原有 UID、GID、mode、mtime。包含多硬链接、未知扩展属性、ACL、特殊标志、非规范权限或部分已压缩的包会跳过。至少一个文件达到 16 KiB 才进入压缩，包级分配空间至少减少 10% 才交换目录。
- 路径锁、共享 GC 锁和工作器锁配合使用。退出恢复时以当前注册项为准。恢复状态为 blocked 时保留私有状态目录，检查原因，勿手工删除事务记录或清空基线。

## 验证记录

- Mac 33 项测试通过，包含临时 GUI 域 launchd 自动调度、重装排除、基线篡改拒绝、并发安装和修复、GC、中断恢复、旧目录引用及运行中的程序。Linux 10 项通用测试通过。
- 安装时在实际 /nix 卷的私有目录内新建独立 Store，以 root 混合 wheel 与 nixbld 组验证，仅压缩新增包，节省 1,339,392 字节，复跑无重复处理。安装结束后该独立 Store 已清理。
- 生产初次任务报告 0 个处理项。随后普通用户经 Lix daemon 添加全新的一次性合成测试包，注册 ID 582366。下一次自然调度处理 1 项，耗时 1,351.1 ms。数据文件保持 1,400,049 字节逻辑长度，分配量从 1,400,832 降到 12,288 字节，标志出现 UF_COMPRESSED。文件内容、NAR 哈希、注册 ID、符号链接、UID 0、GID 350、模式和 mtime 均通过复核。合成数据重复度高，真实包的收益参考 [14 包实测](validation.md)。
- 使用 Lix 定向删除了 1 个测试路径。Lix 在枚举引用时另外清理了 25 个失效的自动 GC 根链接和 1 个旧临时根记录。保留一个 0 字节的测试包 .lock，交由 Lix 日常维护清理。复查 130,016 个原有顶层路径全部存在且 ctime 早于登记时间。
- 未主动重启 Mac，也未进行物理断电试验。系统卷挂载、Lix 内部表或锁约定、CLT Python 路径变化后需复查服务状态。

## 暂停与恢复

仅需暂停本次开机期间的任务时，管理员可卸载当前已加载的 job，保留安装文件和状态。已经压缩的文件仍由 macOS 读取。

```sh
sudo /bin/launchctl bootout system/local.lix-apfs
```

若要跨重启保持停用，执行 `sudo /bin/launchctl disable system/local.lix-apfs`。恢复时保留原登记文件，按以下顺序启用并加载已卸载的任务。

```sh
sudo /bin/launchctl enable system/local.lix-apfs
sudo /bin/launchctl bootstrap system /Library/LaunchDaemons/local.lix-apfs.plist
```

## 新机器首次安装

当前 Mac 已完成安装，不要重复执行。全新机器需使用相同的目录布局、CLT、Lix、APFS 和多用户权限，且需先核实该版本适配。安装器遇到已有服务、代码目录或状态目录会停止。以下命令只适用于这一发行包，在 Mac 本地终端运行。默认预检无写入，第二次调用使用本机 sudo 授权。

```sh
python3 build.py
SHA=7e07c4eb1204790a3ad5ee7ee689de4b6ca42ccff3adf647a77c6266771b5128
python3 deploy.py --sha256 "$SHA"
python3 deploy.py --mode sudo --sha256 "$SHA"
```

图形会话也可选择 `--mode dialog` 调用系统认证。直接 SSH 会话可能返回 -60007。勿通过聊天发送管理员密码。安装器先核验摘要并从私有目录运行，经过隔离测试才进行登记和加载。加载失败会卸载本次创建的任务并保留事务状态用于诊断。
