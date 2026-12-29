import SwiftUI
import AppKit

@main
struct CompactApp: App {
    @StateObject private var model = Browser()
    var body: some Scene {
        Window("APFS Compact", id: "main") {
            WorkspaceView(model: model)
                .frame(minWidth: 980, minHeight: 580)
                .task { await model.start() }
                .onChange(of: model.writing) { _, writing in
                    for window in NSApp.windows where window.canBecomeMain {
                        window.standardWindowButton(.closeButton)?.isEnabled = !writing
                    }
                }
        }
        .defaultSize(width: 1160, height: 750)
        .commands {
            CommandGroup(after: .newItem) {
                Button("添加目录…") { model.choose() }.keyboardShortcut("o")
                Button("试压所选项") { if let item = model.selected { model.scan(item, estimate: true) } }
                    .keyboardShortcut("r").disabled(model.busy || model.selected == nil)
            }
            CommandGroup(replacing: .appTermination) {
                Button("退出 APFS Compact") { NSApp.terminate(nil) }
                    .keyboardShortcut("q").disabled(model.writing)
            }
        }
    }
}

struct FileIcon: View {
    let item: Target
    let size: CGFloat
    var body: some View {
        Image(nsImage: NSWorkspace.shared.icon(forFile: item.path))
            .resizable().interpolation(.high).frame(width: size, height: size)
    }
}

struct WorkspaceView: View {
    @ObservedObject var model: Browser

    var body: some View {
        NavigationSplitView {
            List(selection: $model.section) {
                Section("发现") {
                    sidebar(.apps)
                    sidebar(.tools)
                }
                Section("我的分析") {
                    sidebar(.folders)
                    sidebar(.history)
                }
            }
            .navigationSplitViewColumnWidth(min: 155, ideal: 180, max: 240)
            .safeAreaInset(edge: .bottom) {
                Button { model.choose() } label: {
                    Label("添加目录…", systemImage: "plus.circle").frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.plain).padding()
            }
        } detail: {
            VStack(spacing: 0) {
                if model.section == .history {
                    history
                } else {
                    HSplitView {
                        listing.frame(minWidth: 425, idealWidth: 560, maxWidth: .infinity, maxHeight: .infinity)
                        inspector.frame(minWidth: 330, idealWidth: 372, maxWidth: 500, maxHeight: .infinity)
                    }
                }
                Divider()
                statusBar
            }
            .navigationTitle(model.section.rawValue)
            .toolbar {
                ToolbarItemGroup {
                    if model.section != .history {
                        Button { model.scan(model.visible, estimate: false) } label: {
                            Label("刷新占用", systemImage: "arrow.clockwise")
                        }
                        .disabled(model.busy || model.visible.isEmpty)
                        .help("重新统计列表中的目录，清除旧试压结果")
                    }
                    Button { model.choose() } label: { Label("添加目录", systemImage: "folder.badge.plus") }
                        .help("选择任意目录（⌘O）")
                }
            }
        }
        .dropDestination(for: URL.self) { urls, _ in
            for url in urls where url.isFileURL { model.open(url) }
            return !urls.isEmpty
        }
        .alert("APFS Compact", isPresented: Binding(get: { model.message != nil },
                                                   set: { if !$0 { model.message = nil } })) {
            Button("好", role: .cancel) {}
        } message: { Text(model.message ?? "") }
        .sheet(item: $model.pending) { item in confirm(item) }
        .onChange(of: model.query) { _, _ in
            if !model.visible.contains(where: { $0.path == model.selection }) { model.selection = model.visible.first?.path }
        }
    }

    func sidebar(_ id: SectionID) -> some View {
        Label(id.rawValue, systemImage: id.icon).tag(id)
    }

    var statusBar: some View {
        HStack(spacing: 8) {
            if model.busy || model.cataloguing {
                ProgressView().controlSize(.small)
            } else {
                Image(systemName: "checkmark.circle").foregroundStyle(.secondary)
            }
            Text(model.busy ? model.status : model.cataloguing ? "正在统计应用占用，仅查看文件信息…" :
                    model.notice.isEmpty ? "分析与试压不会修改文件" : model.notice)
                .lineLimit(1).truncationMode(.middle)
            Spacer()
            if model.busy && !model.writing {
                Button("停止") { model.stop() }.controlSize(.small)
            }
        }
        .font(.callout).padding(.horizontal, 14).frame(height: 36)
    }

    var listing: some View {
        let objects = model.visible
        return VStack(spacing: 0) {
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField("按名称或路径筛选", text: $model.query).textFieldStyle(.plain)
                if !model.query.isEmpty {
                    Button { model.query = "" } label: { Image(systemName: "xmark.circle.fill") }.buttonStyle(.plain)
                }
                Picker("排序", selection: $model.order) {
                    ForEach(Ordering.allCases, id: \.self) { Text($0.rawValue) }
                }.labelsHidden().fixedSize().controlSize(.small)
            }.padding(.horizontal, 14).frame(height: 44)
            Divider()
            Table(objects, selection: $model.selection) {
                TableColumn("名称") { item in
                    HStack(spacing: 9) {
                        FileIcon(item: item, size: 32)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.name).lineLimit(1).truncationMode(.middle)
                            if item.failure != nil {
                                Text("无法访问").foregroundStyle(.orange).font(.caption)
                            } else if item.replacementRestriction != nil {
                                Text("仅可导出副本").font(.caption).foregroundStyle(.secondary)
                            } else {
                                Text(item.app ? (item.version.isEmpty ? "应用程序" : item.version) : item.path)
                                    .font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                            }
                        }
                    }.padding(.vertical, 4)
                }.width(min: 160, ideal: 240)
                TableColumn("占用") { item in
                    Text(item.scan.map { bytes($0.report.allocated) } ?? "—")
                        .monospacedDigit().frame(maxWidth: .infinity, alignment: .trailing)
                }.width(min: 80, ideal: 96, max: 125)
                TableColumn("预计可省") { item in
                    if let scan = item.scan, scan.plan != nil {
                        Text(bytes(scan.report.saving)).monospacedDigit().fontWeight(.medium)
                            .frame(maxWidth: .infinity, alignment: .trailing)
                    } else {
                        Text("未试压").foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .trailing)
                    }
                }.width(min: 82, ideal: 96, max: 125)
            }
            .contextMenu(forSelectionType: String.self) { ids in
                if let id = ids.first, let item = objects.first(where: { $0.id == id }) {
                    if item.app {
                        if item.replacementRestriction == nil {
                            Button("压缩应用…") { model.pending = item }.disabled(model.busy)
                        }
                        Button("导出压缩副本…") { model.apply(item, export: true) }.disabled(model.busy)
                    }
                    Button("只读试压") { model.scan(item, estimate: true) }.disabled(model.busy)
                    Button("在访达中显示") { reveal(id) }
                    if item.section == .folders {
                        Button("从列表移除") { model.remove(item) }.disabled(model.busy)
                    }
                }
            } primaryAction: { ids in
                if !model.busy, let item = objects.first(where: { ids.contains($0.id) }) {
                    if item.replacementRestriction != nil { model.apply(item, export: true) }
                    else if item.app { model.pending = item }
                    else { model.scan(item, estimate: true) }
                }
            }
            .overlay {
                if objects.isEmpty && !model.cataloguing {
                    if model.section == .folders && model.query.isEmpty {
                        ContentUnavailableView {
                            Label("分析任意目录", systemImage: "folder.badge.plus")
                        } description: {
                            Text("把文件夹拖到窗口中，或从访达选择。")
                        } actions: {
                            Button("选择目录…") { model.choose() }
                        }
                    } else { ContentUnavailableView("没有匹配项", systemImage: "magnifyingglass") }
                }
            }
            Divider()
            HStack {
                Text("\(objects.count) 项").foregroundStyle(.secondary)
                Spacer()
                if model.section != .tools {
                    Button("试压列表中的 \(objects.count) 项") { model.scan(objects, estimate: true) }
                        .disabled(model.busy || objects.isEmpty).help("只读编码，可能耗时较长")
                }
            }.padding(.horizontal, 14).frame(height: 42)
        }
    }

    @ViewBuilder var inspector: some View {
        if let item = model.selected {
            Inspector(model: model, item: item).id(item.id)
        } else {
            ContentUnavailableView("选择一个项目", systemImage: "sidebar.right",
                                   description: Text("查看空间分布、近期变化和可压缩收益。"))
        }
    }

    @ViewBuilder var history: some View {
        if model.records.isEmpty {
            ContentUnavailableView("还没有压缩记录", systemImage: "clock.arrow.circlepath",
                description: Text("压缩后可在这里复查，确认实际留下了多少收益。"))
        } else {
            List(model.records) { entry in
                HStack(alignment: .top, spacing: 15) {
                    Image(systemName: entry.copy ? "app.badge.checkmark" : "folder").font(.title).foregroundStyle(.tint)
                    VStack(alignment: .leading, spacing: 5) {
                        Text(URL(fileURLWithPath: entry.path).lastPathComponent).font(.headline)
                        Text(entry.path).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                        Text("\(entry.date.formatted()) · \(entry.entries.count) 个文件").font(.caption).foregroundStyle(.secondary)
                        Text((entry.copy ? "副本内减少 " : "分配量减少 ") + bytes(entry.saving)).fontWeight(.medium)
                        if !entry.copy && entry.path.lowercased().hasSuffix(".app") {
                            Text("原件已移入废纸篓，清理前仍占空间。").font(.caption).foregroundStyle(.secondary)
                        }
                        if entry.skipped > 0 {
                            Text("另有 \(entry.skipped) 个候选未替换").font(.callout).foregroundStyle(.secondary)
                        }
                        if let text = model.retained[entry.id] { Text(text).foregroundStyle(.teal) }
                    }
                    Spacer()
                    if let original = entry.originalInTrash {
                        Button("查看原件") { reveal(original) }.help("在废纸篓中定位原应用（如仍存在）")
                    }
                    Button("显示") { reveal(entry.path) }
                    Button("复查留存") { model.check(entry) }.disabled(model.busy)
                }.padding(.vertical, 10)
            }.safeAreaInset(edge: .bottom) {
                Text("只计入仍压缩、身份与大小及修改时间不变、分配量未增加的文件。留存收益不超过原记录。")
                    .font(.callout).foregroundStyle(.secondary).padding()
            }
        }
    }

    func confirm(_ item: Target) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            Label(item.app ? "压缩 " + item.name : "压缩所选目录中的文件", systemImage: item.app ? "arrow.down.to.line" : "exclamationmark.triangle")
                .font(.title2.bold())
            Text(item.path).textSelection(.enabled).fontWeight(.medium)
            if let scan = item.scan, scan.plan != nil {
                Text("试压清单：\(scan.report.candidates) 个文件，预计可省 \(bytes(scan.report.saving))。")
            }
            Text(item.app ?
                "请先退出应用和更新器。将自动试压并校验签名、内容和权限，压缩版放回原路径，原件移入废纸篓。确认新版本可用后再清理原件以释放空间。\n\n不重新签名。macOS 可能重新标记来源，个别授权或文件书签可能需要更新。" :
                "请先关闭使用此目录的程序，确认内容可再生成或已备份。不要处理数据库、同步目录或不可替代的资料。\n\n文件将逐个校验并替换，文件身份和目录时间会变化。操作不是整树事务，没有一键撤销；占用检查不能阻止并发写入。")
            HStack {
                Spacer()
                Button("取消", role: .cancel) { model.pending = nil }.keyboardShortcut(.cancelAction)
                Button(item.app ? "压缩并替换" : "确认压缩") {
                    model.pending = nil
                    DispatchQueue.main.async { model.apply(item) }
                }.buttonStyle(.borderedProminent)
            }
        }.padding(25).frame(width: 460)
    }
}

func reveal(_ path: String) {
    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
}

struct Inspector: View {
    @ObservedObject var model: Browser
    let item: Target

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 15) {
                HStack(spacing: 10) {
                    FileIcon(item: item, size: 47)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(item.name).font(.title3.bold()).lineLimit(2)
                        if !item.version.isEmpty { Text(item.version).foregroundStyle(.secondary) }
                    }
                    Spacer()
                    Button { reveal(item.path) } label: { Image(systemName: "arrow.up.forward.square") }
                        .buttonStyle(.plain).help("在访达中显示")
                }
                Text(item.path).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                if let failure = item.failure { Text(failure).foregroundStyle(.orange) }
                if let scan = item.scan { space(scan) }
                else if !item.app {
                    Button("统计目录占用") { model.scan(item) }.disabled(model.busy)
                }
                if !item.app && (item.scan?.report.canWrite ?? true) { policy }
                actions
                Divider()
                evidence
                if let scan = item.scan, !item.app && !scan.groups.isEmpty { breakdown(scan) }
                if item.section == .folders {
                    Divider()
                    Button("从列表移除") { model.remove(item) }.disabled(model.busy).help("不会删除文件")
                }
            }.padding(18).frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(.background.secondary)
    }

    func space(_ scan: Scan) -> some View {
        let r = scan.report
        let tested = scan.plan != nil
        return VStack(alignment: .leading, spacing: 9) {
            Text(tested ? (item.app ? "应用预计减少" : r.canWrite ? "预计可省" : "理论可省 · 仅分析") : "文件分配量").foregroundStyle(.secondary)
            Text(bytes(tested ? r.saving : r.allocated)).font(.system(size: 30, weight: .semibold, design: .rounded))
                .monospacedDigit().foregroundStyle(tested ? Color.teal : Color.primary)
            if tested {
                ProgressView(value: Double(r.saving), total: Double(max(1, r.allocated))).tint(.teal)
                LabeledContent("当前占用", value: bytes(r.allocated))
                LabeledContent("试压命中", value: "\(r.candidates.formatted()) / \(r.tested.formatted()) 个文件")
                LabeledContent("其中静置 ≥ 90 天", value: bytes(r.coldSaving))
                if r.shared + r.locked > 0 {
                    Text("共享或硬链接 \(r.shared.formatted()) · 权限、策略或标签限制 \(r.locked.formatted())")
                        .foregroundStyle(.secondary).font(.caption)
                }
            } else {
                Text("\(r.files.formatted()) 个文件").foregroundStyle(.secondary)
            }
            if r.compressed > 0 { LabeledContent("已压缩文件占用", value: bytes(r.compressedBytes)) }
            if r.skipped + r.errors > 0 {
                Text("未读或跳过 \((r.skipped + r.errors).formatted()) 项，结果不含这些内容。").foregroundStyle(.orange).font(.caption)
            }
            if !r.canWrite && !r.bundle {
                Text("仅分析：需要本人拥有、非共享且可写的 4 KiB APFS 目录，不支持系统或受管理路径。")
                    .font(.callout).foregroundStyle(.secondary)
            }
        }
    }

    var policy: some View {
        VStack(alignment: .leading, spacing: 9) {
            Picker("静置时间", selection: Binding(get: { item.policy.days }, set: {
                model.setPolicy(Policy(days: $0, writable: item.policy.writable), path: item.path)
            })) {
                Text("不限").tag(0)
                ForEach([7, 30, 90, 180], id: \.self) { Text("至少 \($0) 天").tag($0) }
            }
            Toggle("包含有写权限的文件", isOn: Binding(get: { item.policy.writable }, set: {
                model.setPolicy(Policy(days: item.policy.days, writable: $0), path: item.path)
            })).toggleStyle(.checkbox)
            if item.policy.writable { Text("仅建议对已停用、可重新生成的内容开启。").font(.caption).foregroundStyle(.secondary) }
        }.disabled(model.busy)
    }

    var actions: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                if item.replacementRestriction != nil {
                    Button("导出压缩副本…") { model.apply(item, export: true) }.buttonStyle(.borderedProminent)
                } else if item.app {
                    Button("压缩应用…") { model.pending = item }.buttonStyle(.borderedProminent)
                }
                Button(item.scan?.plan == nil ? "只读试压" : "重新试压") { model.scan(item, estimate: true) }
                    .help("实际编码，不写回文件（⌘R）")
                if item.app && item.replacementRestriction == nil {
                    Menu {
                        Button("导出压缩副本…") { model.apply(item, export: true) }
                    } label: { Image(systemName: "ellipsis") }
                    .menuStyle(.borderlessButton).fixedSize().help("更多操作")
                } else if !item.app, let scan = item.scan, scan.plan != nil, scan.report.saving > 0, scan.report.canWrite {
                    Button("压缩…") { model.pending = item }.buttonStyle(.borderedProminent)
                }
            }.disabled(model.busy)
            Text(item.replacementRestriction ?? (item.app ? "自动试压，校验通过后原路径替换。原件移入废纸篓。" :
                    "单文件至少节省 10%。快照和共享块会影响实际释放量。"))
                .foregroundStyle(.secondary).font(.caption)
            if item.scan?.plan != nil && item.snapshots == nil {
                Text("未核实此卷的快照状态。").font(.caption).foregroundStyle(.secondary)
            }
            if let count = item.snapshots, count > 0 {
                Text("此卷有 \(count) 个快照，旧数据块可能仍被保留。").foregroundStyle(.orange).font(.callout)
            }
        }
    }

    var evidence: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("稳定性线索").font(.headline)
            if let r = item.scan?.report {
                LabeledContent("近 30 天有变化的文件", value: bytes(r.recentBytes))
                    .help("创建、内容修改、状态变更三者取最近时间，不代表写入频率")
            }
            if let version = item.cask {
                LabeledContent("Homebrew Cask", value: version)
                if !item.version.isEmpty && version != item.version {
                    Text("版本标记不同，可能是格式差异或独立更新。").font(.caption).foregroundStyle(.secondary)
                }
            }
            if let text = item.installations { Text("安装收据 · " + text).font(.callout) }
            if let a = item.activity {
                if a.complete {
                    Text("约 \(a.days) 天的 FSEvents 历史").fontWeight(.medium)
                    LabeledContent("内容修改事件", value: a.modified.formatted())
                    LabeledContent("新增、移除或改名事件", value: a.replaced.formatted())
                    LabeledContent("扩展属性事件", value: a.metadata.formatted())
                    Text("事件可能合并，无法证明从未以可写方式打开。").font(.caption).foregroundStyle(.secondary)
                } else {
                    Text("历史不可用、超时或有缺口，不能判断稳定性。").foregroundStyle(.secondary)
                }
            }
            if let usage = item.usage {
                Text("上次检查：占用 \(usage.open.count) 条路径，其中 \(usage.writable.count) 条可写打开。")
                    .foregroundStyle(usage.writable.isEmpty ? Color.secondary : Color.orange)
                if !usage.owners.isEmpty { Text(usage.owners).fontWeight(.medium) }
                if let name = usage.example { Text(name).textSelection(.enabled).font(.caption) }
                Text("仅为当前用户的瞬时快照，短暂打开可能漏检。").font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                Button(item.activity == nil ? "查看近期变化" : "重新查询变化") { model.activity(item) }
                    .help("按需回放此目录的 FSEvents 历史，不常驻监听")
                Button("检查当前占用") { model.usage(item) }.help("查看此刻是否有文件以可写方式打开")
            }.disabled(model.busy)
        }
    }

    func breakdown(_ scan: Scan) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider()
            Text(scan.plan == nil ? "占用最大的子目录" : "预计可省最多的子目录").font(.headline)
            ForEach(scan.groups.prefix(10)) { group in
                Button {
                    if !group.id.isEmpty { model.open(URL(fileURLWithPath: item.path).appendingPathComponent(group.id)) }
                } label: {
                    HStack {
                        Text(group.id.isEmpty ? "本层文件" : group.id).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        Text(bytes(scan.plan == nil ? group.bytes : group.saving)).monospacedDigit().foregroundStyle(.secondary)
                        if !group.id.isEmpty { Image(systemName: "chevron.right").font(.caption) }
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain).disabled(group.id.isEmpty || model.busy)
            }
        }
    }
}
