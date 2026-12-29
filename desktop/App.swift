import SwiftUI
import AppKit

#if !TESTING
@main
#endif
struct CompactApp: App {
    @StateObject private var model = Browser()
    var body: some Scene {
        Window("APFS Compact", id: "main") {
            WorkspaceView(model: model)
                .task { await model.start() }
                .onChange(of: model.writing) { _, writing in
                    for window in NSApp.windows where window.canBecomeMain {
                        window.standardWindowButton(.closeButton)?.isEnabled = !writing
                    }
                }
        }
        .windowResizability(.contentMinSize)
        .defaultSize(width: 1230, height: 750)
        .commands {
            CommandGroup(after: .newItem) {
                Button("添加目录…") { model.choose() }.keyboardShortcut("o")
                Button("刷新所选") { model.scan(model.selected) }
                    .keyboardShortcut("r").disabled(model.busy || model.selected.isEmpty)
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
        let objects = model.visible
        let chosen = objects.filter { model.selection.contains($0.id) }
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
                GeometryReader { space in
                    // Don't let a remembered inspector width push either edge offscreen.
                    let width = space.size.width
                    let listMinimum: CGFloat = 505
                    let inspectorMinimum: CGFloat = 330
                    let inspectorRoom = width - listMinimum - 1
                    if model.section == .history {
                        history(compact: width < 600)
                    } else if inspectorRoom >= inspectorMinimum {
                        HSplitView {
                            listing(objects, chosen: chosen, compact: false)
                                .frame(minWidth: listMinimum, idealWidth: 660, maxWidth: .infinity, maxHeight: .infinity)
                            inspector(chosen, stacked: false)
                                .frame(minWidth: inspectorMinimum, idealWidth: min(372, inspectorRoom),
                                       maxWidth: min(500, inspectorRoom), maxHeight: .infinity)
                        }
                    } else {
                        VSplitView {
                            listing(objects, chosen: chosen, compact: width < listMinimum)
                                .frame(maxWidth: .infinity, minHeight: 245, idealHeight: 365, maxHeight: .infinity)
                            inspector(chosen, stacked: true)
                                .frame(maxWidth: .infinity, minHeight: 145, idealHeight: 260, maxHeight: .infinity)
                        }
                    }
                }
                Divider()
                statusBar
            }
            .navigationTitle(model.section.rawValue)
            .toolbar {
                ToolbarItemGroup {
                    if model.section != .history {
                        Button { model.scan(objects) } label: {
                            Label("刷新占用", systemImage: "arrow.clockwise")
                        }
                        .disabled(model.busy || objects.isEmpty)
                        .help("刷新当前列表")
                    }
                    Button { model.choose() } label: { Label("添加目录", systemImage: "folder.badge.plus") }
                        .help("选择任意目录（⌘O）")
                }
            }
        }
        .frame(minWidth: 600, minHeight: 540)
        .dropDestination(for: URL.self) { urls, _ in
            model.open(urls)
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
        .sheet(item: $model.pending) { Confirmation(model: model, batch: $0) }
        .sheet(isPresented: $model.showResult) {
            if let result = model.batchResult { BatchReport(model: model, result: result) }
        }
        .onChange(of: model.query) { _, _ in model.reconcileSelection() }
        .onChange(of: model.filter) { _, _ in model.reconcileSelection() }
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
            } else if model.canStopQueue {
                Button(model.stopping ? "正在收尾…" : "当前项完成后停止") { model.stop() }
                    .disabled(model.stopping).controlSize(.small)
            } else if !model.busy && model.batchResult != nil {
                Button("批量结果") { model.showResult = true }.controlSize(.small)
            }
        }
        .font(.callout).padding(.horizontal, 14).frame(height: 36)
    }

    func listing(_ objects: [Target], chosen: [Target], compact: Bool) -> some View {
        VStack(spacing: 0) {
            Overview(items: objects, compact: compact)
            Divider()
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField(compact ? "筛选" : "筛选名称或路径", text: $model.query).textFieldStyle(.plain)
                if !model.query.isEmpty {
                    Button { model.query = "" } label: { Image(systemName: "xmark.circle.fill") }.buttonStyle(.plain)
                }
                Picker("状态", selection: $model.filter) {
                    ForEach(CompressionFilter.allCases, id: \.self) { Text($0.rawValue) }
                }.labelsHidden().fixedSize().controlSize(.small)
                Picker("排序", selection: $model.order) {
                    ForEach(Ordering.allCases, id: \.self) { Text($0.rawValue) }
                }.labelsHidden().fixedSize().controlSize(.small)
            }.padding(.horizontal, 14).frame(height: 44)
            Divider()
            Table(objects, selection: $model.selection) {
                TableColumn("名称 / 状态") { item in TargetLabel(item: item) }
                    .width(min: compact ? 118 : 158, ideal: compact ? 164 : 236)
                TableColumn("占用") { item in
                    Text(item.scan.map { bytes($0.report.allocated) } ?? "—")
                        .monospacedDigit().frame(maxWidth: .infinity, alignment: .trailing)
                }.width(min: 80, ideal: 96, max: 125)
                TableColumn("已节省") { item in
                    VStack(alignment: .trailing, spacing: 1) {
                        Text(item.scan.map { bytes($0.report.saving) } ?? "—")
                            .foregroundStyle((item.scan?.report.saving ?? 0) > 0 ? Color.teal : .secondary)
                        if compact, let scan = item.scan {
                            Text(percentage(scan.report.fraction)).font(.caption).foregroundStyle(.secondary)
                        }
                    }.monospacedDigit().frame(maxWidth: .infinity, alignment: .trailing)
                }.width(min: 80, ideal: 96, max: 125)
                if !compact {
                    TableColumn("比例") { item in
                        Text(item.scan.map { percentage($0.report.fraction) } ?? "—")
                            .monospacedDigit().frame(maxWidth: .infinity, alignment: .trailing)
                    }.width(min: 60, ideal: 69, max: 86)
                }
            }
            .contextMenu(forSelectionType: String.self) { ids in
                let list = objects.filter { ids.contains($0.id) }
                if !list.isEmpty {
                    if list.count > 1 || list.first?.replacementRestriction == nil {
                        Button(list.count > 1 ? "批量压缩…" : "压缩…") { model.request(list) }.disabled(model.busy)
                    }
                    Button("刷新所选") { model.scan(list) }.disabled(model.busy)
                    if list.count == 1, let item = list.first, item.app {
                        Button("导出压缩副本…") { model.export(item) }.disabled(model.busy)
                    }
                    Button("在访达中显示") { NSWorkspace.shared.activateFileViewerSelecting(list.map { URL(fileURLWithPath: $0.path) }) }
                    if model.section == .folders {
                        Button("从列表移除") { model.remove(list) }.disabled(model.busy)
                    }
                }
            } primaryAction: { ids in
                let list = objects.filter { ids.contains($0.id) }
                if !model.busy, let item = list.first {
                    if list.count > 1 { model.request(list) }
                    else if item.replacementRestriction != nil { model.export(item) }
                    else if item.app { model.request(list) }
                    else { model.scan(list) }
                }
            }
            .overlay {
                if objects.isEmpty && !model.cataloguing {
                    if model.section == .folders && model.query.isEmpty && model.filter == .all {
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
                Text("\(objects.count) 项 · 已选 \(chosen.count)").foregroundStyle(.secondary)
                Spacer()
                Button("全选") { model.selection = Set(objects.map(\.id)) }
                    .disabled(objects.isEmpty || chosen.count == objects.count)
                Button("批量压缩…") { model.request(chosen) }
                    .disabled(model.busy || chosen.count < 2)
            }.padding(.horizontal, 14).frame(height: 42)
        }
    }

    @ViewBuilder func inspector(_ chosen: [Target], stacked: Bool) -> some View {
        if chosen.count > 1 {
            SelectionInspector(model: model, items: chosen, stacked: stacked)
        } else if let item = chosen.first {
            Inspector(model: model, item: item, stacked: stacked).id(item.id)
        } else {
            ContentUnavailableView("选择项目", systemImage: "sidebar.right",
                                   description: Text("按住 ⌘ 或 ⇧ 可多选"))
        }
    }

    @ViewBuilder func history(compact: Bool) -> some View {
        if model.records.isEmpty {
            ContentUnavailableView("还没有压缩记录", systemImage: "clock.arrow.circlepath",
                description: Text("压缩后可复查节省的空间"))
        } else {
            List(model.records) { entry in
                let row = compact ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
                                  : AnyLayout(HStackLayout(alignment: .top, spacing: 15))
                row {
                    HStack(alignment: .top, spacing: 15) {
                        Image(systemName: entry.copy ? "app.badge.checkmark" : "folder").font(.title).foregroundStyle(.tint)
                        VStack(alignment: .leading, spacing: 5) {
                            Text(URL(fileURLWithPath: entry.path).lastPathComponent).font(.headline)
                            Text(entry.path).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                            Text("\(entry.date.formatted()) · \(entry.entries.count) 个文件").font(.caption).foregroundStyle(.secondary)
                            HStack {
                                Text((entry.copy ? "副本节省 " : "本次节省 ") + bytes(entry.saving))
                                if let before = entry.beforeBytes, before > 0 {
                                    Text(percentage(Double(entry.saving) / Double(before))).foregroundStyle(.teal)
                                }
                            }.fontWeight(.medium)
                            if !entry.copy && entry.path.lowercased().hasSuffix(".app") {
                                Text("原件在废纸篓中仍占空间").font(.caption).foregroundStyle(.secondary)
                            }
                            if let status = entry.sourceSignature {
                                Text(status.label).font(.callout).foregroundStyle(.secondary)
                            }
                            if entry.skipped > 0 {
                                Text("跳过 \(entry.skipped) 个文件").font(.callout).foregroundStyle(.secondary)
                            }
                            if let text = model.retained[entry.id] { Text(text).foregroundStyle(.teal) }
                        }
                    }
                    if !compact { Spacer() }
                    HStack(spacing: 15) {
                        if let original = entry.originalInTrash {
                            Button("查看原件") { reveal(original) }.help("在废纸篓中显示")
                        }
                        Button("显示") { reveal(entry.path) }
                        Button("复查留存") { model.check(entry) }.disabled(model.busy)
                    }.fixedSize()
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

}

struct TargetLabel: View {
    let item: Target
    var state: String {
        if item.failure != nil { return "无法访问" }
        guard let report = item.scan?.report else { return "未统计" }
        if report.compressed > 0 { return "已压缩" }
        return report.errors > 0 ? "统计不完整" : "未压缩"
    }

    var body: some View {
        HStack(spacing: 9) {
            FileIcon(item: item, size: 32)
            VStack(alignment: .leading, spacing: 2) {
                Text(item.name).lineLimit(1).truncationMode(.middle)
                HStack(spacing: 5) {
                    Text(state).foregroundStyle(item.failure != nil ? Color.orange :
                        (item.scan?.report.compressed ?? 0) > 0 ? .teal : .secondary)
                    if item.needsAdministrator {
                        Image(systemName: "lock").accessibilityLabel("需管理员授权").help("需管理员授权")
                    } else if item.replacementRestriction != nil {
                        Text("· 仅导出").foregroundStyle(.secondary)
                    } else if !item.app {
                        Text(item.path).foregroundStyle(.secondary).truncationMode(.middle)
                    }
                }.font(.caption).lineLimit(1)
            }
        }.padding(.vertical, 4).help(item.path)
    }
}

func reveal(_ path: String) {
    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
}

struct Inspector: View {
    @ObservedObject var model: Browser
    let item: Target
    let stacked: Bool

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
                if stacked { actions }
                Text(item.path).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                if let failure = item.failure { Text(failure).foregroundStyle(.orange) }
                if let scan = item.scan {
                    Footprint(totals: Totals([item]))
                    let excluded = scan.report.skipped + scan.report.errors
                    if excluded > 0 {
                        Text("未计入 \(excluded.formatted()) 项").foregroundStyle(.orange).font(.caption)
                    }
                }
                if !item.app && (item.scan?.report.canWrite ?? true) {
                    DirectoryPolicy(model: model, items: [item])
                }
                if !stacked { actions }
                Divider()
                evidence
                if let scan = item.scan, !item.app && !scan.groups.isEmpty { breakdown(scan) }
                if item.section == .folders {
                    Divider()
                    Button("从列表移除") { model.remove([item]) }.disabled(model.busy).help("不会删除文件")
                }
            }.padding(18).frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(.background.secondary)
    }

    var actions: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                if item.replacementRestriction != nil {
                    Button("导出压缩副本…") { model.export(item) }.buttonStyle(.borderedProminent)
                } else if item.app || item.scan?.report.canWrite == true {
                    Button(item.app ? "压缩应用…" : "压缩…") { model.request([item]) }.buttonStyle(.borderedProminent)
                }
                Button(item.scan == nil ? "统计占用" : "刷新") { model.scan([item]) }
                    .help("刷新当前状态（⌘R）")
                if item.app && item.replacementRestriction == nil {
                    Menu {
                        Button("导出压缩副本…") { model.export(item) }
                    } label: { Image(systemName: "ellipsis") }
                    .menuStyle(.borderlessButton).fixedSize().help("更多操作")
                }
            }.disabled(model.busy)
            if let why = item.replacementRestriction {
                Text(why).foregroundStyle(.secondary).font(.caption)
            } else if item.app {
                Text(item.needsAdministrator ? "需管理员授权，原件移入废纸篓。" : "原位替换，原件移入废纸篓。")
                    .foregroundStyle(.secondary).font(.caption)
            } else if let r = item.scan?.report {
                Text(r.canWrite ? "仅压缩可节省至少 10% 的文件。" : "仅分析。压缩需自有、非共享的可写 4 KiB APFS 目录。")
                    .foregroundStyle(.secondary).font(.caption)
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
            Text("占用最多").font(.headline)
            ForEach(scan.groups.prefix(10)) { group in
                Button {
                    if !group.id.isEmpty { model.open([URL(fileURLWithPath: item.path).appendingPathComponent(group.id)]) }
                } label: {
                    HStack {
                        Text(group.id.isEmpty ? "本层文件" : group.id).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        if group.saving > 0 { Text("省 " + bytes(group.saving)).font(.caption).foregroundStyle(.teal) }
                        Text(bytes(group.bytes)).monospacedDigit().foregroundStyle(.secondary)
                        if !group.id.isEmpty { Image(systemName: "chevron.right").font(.caption) }
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain).disabled(group.id.isEmpty || model.busy)
            }
        }
    }
}
