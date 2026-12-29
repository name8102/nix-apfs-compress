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
                        .help("重新统计占用，清除试压结果")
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
        .alert("系统阻止了替换", isPresented: $model.showAppManagement) {
            Button("打开 App 管理") {
                if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AppBundles") {
                    NSWorkspace.shared.open(url)
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("原件未动。请在「隐私与安全性 → App 管理」中允许 APFS Compact 后重试。")
        }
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
            Text(model.busy ? model.status : model.cataloguing ? "正在统计占用…" :
                    model.notice.isEmpty ? "就绪" : model.notice)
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
                            } else if item.needsAdministrator {
                                Label("需要管理员授权", systemImage: "lock").font(.caption).foregroundStyle(.secondary)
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
                            Button("压缩应用…") { model.requestApp(item) }.disabled(model.busy)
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
                    else if item.app { model.requestApp(item) }
                    else { model.scan(item, estimate: true) }
                }
            }
            .overlay {
                if objects.isEmpty && !model.cataloguing {
                    if model.section == .folders && model.query.isEmpty {
                        ContentUnavailableView {
                            Label("分析任意目录", systemImage: "folder.badge.plus")
                        } description: {
                            Text("将文件夹拖到这里")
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
                    Button("试压全部 \(objects.count) 项") { model.scan(objects, estimate: true) }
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
                                   description: Text("查看占用、变化与预计收益"))
        }
    }

    @ViewBuilder var history: some View {
        if model.records.isEmpty {
            ContentUnavailableView("还没有压缩记录", systemImage: "clock.arrow.circlepath",
                description: Text("压缩后可复查节省的空间"))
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
                            Text("原件在废纸篓中仍占空间").font(.caption).foregroundStyle(.secondary)
                        }
                        if entry.skipped > 0 {
                            Text("跳过 \(entry.skipped) 个文件").font(.callout).foregroundStyle(.secondary)
                        }
                        if let text = model.retained[entry.id] { Text(text).foregroundStyle(.teal) }
                    }
                    Spacer()
                    if let original = entry.originalInTrash {
                        Button("查看原件") { reveal(original) }.help("在废纸篓中显示")
                    }
                    Button("显示") { reveal(entry.path) }
                    Button("复查留存") { model.check(entry) }.disabled(model.busy)
                }
                .buttonStyle(.borderless)
                .accessibilityElement(children: .contain)
                .padding(.vertical, 10)
            }.safeAreaInset(edge: .bottom) {
                Text("仅统计仍压缩、未变化且占用未增加的文件。")
                    .font(.callout).foregroundStyle(.secondary).padding()
            }
        }
    }

    func confirm(_ item: Target) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            Label(item.app ? "压缩 " + item.name : "压缩目录", systemImage: item.app ? "arrow.down.to.line" : "exclamationmark.triangle")
                .font(.title2.bold())
            Text(item.path).textSelection(.enabled).fontWeight(.medium)
            if let scan = item.scan, scan.plan != nil {
                Text("\(scan.report.candidates) 个文件 · 预计可省 \(bytes(scan.report.saving))")
            }
            if item.needsAdministrator {
                Label("本次需管理员授权，保留原属主和权限。", systemImage: "touchid")
                    .foregroundStyle(.secondary)
            }
            Text(item.app ?
                "请先退出应用和更新器。校验后原位替换，原件移入废纸篓。确认应用可用后再清理原件。" :
                "请先停止写入并备份。文件会逐个替换，无法整体撤销。请勿用于数据库、同步目录或唯一副本。")
            HStack {
                Spacer()
                Button("取消", role: .cancel) { model.pending = nil }.keyboardShortcut(.cancelAction)
                Button(item.needsAdministrator ? "授权并压缩" : item.app ? "压缩并替换" : "确认压缩") {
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
                    Text("共享或硬链接 \(r.shared.formatted()) · 受限 \(r.locked.formatted())")
                        .foregroundStyle(.secondary).font(.caption)
                }
            } else {
                Text("\(r.files.formatted()) 个文件").foregroundStyle(.secondary)
            }
            if r.compressed > 0 { LabeledContent("已压缩文件占用", value: bytes(r.compressedBytes)) }
            if r.skipped + r.errors > 0 {
                Text("未计入 \((r.skipped + r.errors).formatted()) 项").foregroundStyle(.orange).font(.caption)
            }
            if !r.canWrite && !r.bundle {
                Text("仅分析。压缩需自有、非共享的可写 4 KiB APFS 目录。")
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
            if item.policy.writable { Text("仅用于闲置、可再生的文件。").font(.caption).foregroundStyle(.secondary) }
        }.disabled(model.busy)
    }

    var actions: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                if item.replacementRestriction != nil {
                    Button("导出压缩副本…") { model.apply(item, export: true) }.buttonStyle(.borderedProminent)
                } else if item.app {
                    Button("压缩应用…") { model.requestApp(item) }.buttonStyle(.borderedProminent)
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
            Text(item.replacementRestriction ?? (item.app ? "原位替换，原件移入废纸篓。" :
                    "仅压缩可节省至少 10% 的文件。"))
                .foregroundStyle(.secondary).font(.caption)
            if item.scan?.plan != nil && item.snapshots == nil {
                Text("快照状态未知").font(.caption).foregroundStyle(.secondary)
            }
            if let count = item.snapshots, count > 0 {
                Text("\(count) 个快照可能保留旧数据块").foregroundStyle(.orange).font(.callout)
            }
        }
    }

    var evidence: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("稳定性线索").font(.headline)
            if let r = item.scan?.report {
                LabeledContent("近 30 天有变化", value: bytes(r.recentBytes))
                    .help("创建、内容修改、状态变更三者取最近时间，不代表写入频率")
            }
            if let version = item.cask {
                LabeledContent("Homebrew Cask", value: version)
                if !item.version.isEmpty && version != item.version {
                    Text("版本标记不一致").font(.caption).foregroundStyle(.secondary)
                }
            }
            if let text = item.installations { Text("安装收据 · " + text).font(.callout) }
            if let a = item.activity {
                if a.complete {
                    Text("约 \(a.days) 天的 FSEvents 历史").fontWeight(.medium)
                    LabeledContent("内容修改事件", value: a.modified.formatted())
                    LabeledContent("新增、移除或改名事件", value: a.replaced.formatted())
                    LabeledContent("扩展属性事件", value: a.metadata.formatted())
                    Text("事件可能合并，不代表写入次数。").font(.caption).foregroundStyle(.secondary)
                } else {
                    Text("历史不足，无法判断。").foregroundStyle(.secondary)
                }
            }
            if let usage = item.usage {
                Text("占用 \(usage.open.count) 项 · 可写打开 \(usage.writable.count) 项")
                    .foregroundStyle(usage.writable.isEmpty ? Color.secondary : Color.orange)
                if item.app && !usage.open.isEmpty {
                    Text(usage.blocking.isEmpty ? "仅外部只读，不阻止替换。" :
                         "\(usage.blocking.count) 项正在使用或无法确认只读，暂停替换。")
                }
                if !usage.owners.isEmpty { Text(usage.owners).fontWeight(.medium) }
                if let name = usage.example { Text(name).textSelection(.enabled).font(.caption) }
                Text("仅反映检查时当前用户的占用。").font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                Button(item.activity == nil ? "查看近期变化" : "重新查询变化") { model.activity(item) }
                    .help("查询目录的 FSEvents 历史")
                Button("检查当前占用") { model.usage(item) }.help("查看此刻是否有文件以可写方式打开")
            }.disabled(model.busy)
        }
    }

    func breakdown(_ scan: Scan) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider()
            Text(scan.plan == nil ? "占用最多" : "预计节省最多").font(.headline)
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
