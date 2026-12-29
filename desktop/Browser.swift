import AppKit
import SwiftUI

func bytes(_ n: Int64) -> String {
    if n == 0 { return "0 B" }
    let units = ["B", "KiB", "MiB", "GiB", "TiB"]
    var size = Double(n), unit = 0
    while size >= 1024 && unit < units.count - 1 { size /= 1024; unit += 1 }
    return size.formatted(.number.precision(.fractionLength(0...(unit > 2 ? 2 : 1)))) + " " + units[unit]
}

enum Ordering: String, CaseIterable {
    case size = "占用最大", saving = "节省最多", ratio = "节省比例", name = "名称"
}

@MainActor
final class Browser: ObservableObject {
    @Published var section: SectionID = .apps {
        didSet {
            if section != oldValue { query = ""; filter = .all; selectFirst() }
        }
    }
    @Published var query = ""
    @Published var order = Ordering.size
    @Published var targets: [Target] = []
    @Published var selection = Set<String>()
    @Published var filter = CompressionFilter.all
    @Published var batchResult: Batch.Result?
    @Published var showResult = false
    @Published var canStopQueue = false
    @Published var stopping = false
    @Published var records: [Receipt] = []
    @Published var retained: [UUID: String] = [:]
    @Published var message: String?
    @Published var showAppManagement = false
    @Published var notice = ""
    @Published var status = ""
    @Published var writing = false
    @Published var cataloguing = true
    @Published var pending: Batch?
    private var job: Task<Void, Never>?
    private var token = UUID()
    private var phase = ""
    private var started = false
    private let defaultsKey = "chosenDirectories"

    var busy: Bool { !status.isEmpty }
    var selected: [Target] { visible.filter { selection.contains($0.id) } }
    var visible: [Target] {
        targets.filter { $0.section == section && filter.matches($0)
            && (query.isEmpty || $0.name.localizedCaseInsensitiveContains(query)
            || $0.path.localizedCaseInsensitiveContains(query)) }.sorted { a, b in
            let x = a.scan?.report, y = b.scan?.report
            if order == .size, x?.allocated != y?.allocated { return (x?.allocated ?? -1) > (y?.allocated ?? -1) }
            if order == .saving, x?.saving != y?.saving { return (x?.saving ?? -1) > (y?.saving ?? -1) }
            if order == .ratio, x?.fraction != y?.fraction { return (x?.fraction ?? -1) > (y?.fraction ?? -1) }
            return a.name.localizedStandardCompare(b.name) == .orderedAscending
        }
    }

    private func selectFirst() { selection = Set(visible.prefix(1).map(\.id)) }

    func reconcileSelection() {
        selection.formIntersection(visible.map(\.id))
        if selection.isEmpty { selectFirst() }
    }

    func start() async {
        guard !started else { return }
        started = true
        let saved = UserDefaults.standard.stringArray(forKey: defaultsKey) ?? []
        let (discovered, receipts) = await Task.detached(priority: .utility) {
            (Discovery.targets() + saved.map { Target.make($0, .folders) }, Receipt.load())
        }.value
        for item in discovered where !targets.contains(where: { $0.path == item.path }) {
            targets.append(item)
        }
        records = receipts
        let interrupted = Replacement.interrupted()
        if !interrupted.isEmpty {
            message = "替换中断。请核对以下位置，勿删除暂存目录：\n" +
                interrupted.map { $0.source + "\n" + $0.backup }.joined(separator: "\n")
        }
        // Don't automatically traverse a restored personal folder or a large Store.
        for item in discovered where item.section == .apps {
            let result = await Task.detached(priority: .utility) { Result { try Service.scan(item.path) } }.value
            if let i = index(item.path), targets[i].scan == nil {
                switch result {
                case .success(let scan): targets[i].scan = scan
                case .failure(let error): targets[i].failure = error.localizedDescription
                }
            }
        }
        cataloguing = false
        reconcileSelection()
    }

    private func index(_ path: String) -> Int? { targets.firstIndex { $0.path == path } }
    private func saveChoices() {
        UserDefaults.standard.set(targets.filter { $0.section == .folders }.map(\.path), forKey: defaultsKey)
    }

    func open(_ urls: [URL]) {
        guard !busy else { return }
        var added = [Target]()
        for url in urls where url.isFileURL {
            do {
                let path = try Service.canonical(url).path
                guard Discovery.directory(path) else { throw Problem("请选择本地目录。") }
                if index(path) == nil { targets.append(Target.make(path, .folders)) }
                if !added.contains(where: { $0.path == path }) { added.append(targets[index(path)!]) }
            } catch { message = error.localizedDescription }
        }
        guard let first = added.first else { return }
        saveChoices()
        section = first.section
        query = ""
        filter = .all
        selection = Set(added.filter { $0.section == section }.map(\.id))
        scan(added.filter { $0.scan == nil })
    }

    func choose() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.treatsFilePackagesAsDirectories = true
        panel.prompt = "添加目录"
        if panel.runModal() == .OK { open(panel.urls) }
    }

    func remove(_ items: [Target]) {
        let paths = Set(items.filter { $0.section == .folders }.map(\.id))
        targets.removeAll { paths.contains($0.id) }
        reconcileSelection()
        saveChoices()
    }

    func setPolicy(_ policy: Policy, path: String) {
        guard let i = index(path), !busy else { return }
        targets[i].policy = policy
    }

    private func run(_ title: String, write: Bool = false,
                     body: @escaping @MainActor (@escaping ACProgress) async throws -> Void) {
        guard !busy else { return }
        status = title
        phase = title
        notice = ""
        writing = write
        let current = UUID()
        token = current
        job = Task {
            let progress: ACProgress = { files, size in
                DispatchQueue.main.async {
                    if self.token == current { self.status = "\(self.phase) · \(files.formatted()) 个文件 · \(bytes(size))" }
                }
                return !Task.isCancelled
            }
            do { try await body(progress) }
            catch is Replacement.AppManagementDenied { showAppManagement = true }
            catch { if !Task.isCancelled { message = error.localizedDescription } }
            status = ""
            token = UUID()
            writing = false
            canStopQueue = false
            stopping = false
            job = nil
        }
    }

    func stop() {
        if writing { stopping = true; return }
        job?.cancel()
        status = "正在停止…"
    }

    func request(_ items: [Target]) {
        guard !busy, !items.isEmpty else { return }
        let missing = items.filter { $0.scan == nil && $0.failure == nil }
        if missing.isEmpty { confirm(items) }
        else { scan(missing, thenConfirm: items.map(\.id)) }
    }

    private func confirm(_ items: [Target]) {
        let batch = Batch(selected: items)
        guard !batch.ready.isEmpty else {
            if items.count > 1 && items.allSatisfy({ $0.app && CompressionFilter.compressed.matches($0) }) {
                notice = "所选应用均已压缩。"
            } else { message = items.count == 1 ? items[0].restriction : "没有可压缩的项目。" }
            return
        }
        guard Totals(batch.ready).overlapping == 0 else {
            message = "所选目录重叠，请只选择其中一层。"
            return
        }
        pending = batch
    }

    func scan(_ list: [Target], thenConfirm ids: [String] = []) {
        guard !list.isEmpty else { return }
        run("统计占用") { [self] progress in
            var failures = 0
            for (offset, item) in list.enumerated() {
                if Task.isCancelled { break }
                let prefix = list.count > 1 ? "\(offset + 1)/\(list.count) · " : ""
                phase = prefix + "统计 " + item.name
                status = phase
                let worker = Task.detached(priority: .userInitiated) {
                    try Service.scan(item.path, progress: progress)
                }
                do {
                    let scan = try await withTaskCancellationHandler(operation: { try await worker.value },
                                                                     onCancel: { worker.cancel() })
                    if let i = index(item.path) {
                        targets[i].scan = scan
                        targets[i].failure = nil
                        targets[i].usage = nil
                        if item.app {
                            let refreshed = Target.make(item.path, item.section)
                            targets[i].needsAdministrator = refreshed.needsAdministrator
                            targets[i].replacementRestriction = refreshed.replacementRestriction
                            targets[i].version = refreshed.version
                        }
                    }
                } catch {
                    if Task.isCancelled { break }
                    failures += 1
                    if let i = index(item.path) {
                        targets[i].failure = error.localizedDescription
                        targets[i].scan = nil
                    }
                }
            }
            if !ids.isEmpty && !Task.isCancelled {
                confirm(ids.compactMap { path in targets.first { $0.id == path } })
            }
            if list.count > 1 {
                notice = Task.isCancelled ? "已停止。" : "已统计 \(list.count - failures) 项" +
                    (failures == 0 ? "" : " · \(failures) 项无法访问")
            }
            reconcileSelection()
        }
    }

    func usage(_ item: Target) {
        run("检查占用") { [self] _ in
            let result = try await Task.detached { try Service.usage(item.path) }.value
            if let i = index(item.path) { targets[i].usage = result }
        }
    }

    func activity(_ item: Target) {
        run("查询近期变化 · " + item.name) { [self] _ in
            let worker = Task.detached(priority: .utility) { ac_activity(item.path) { Task.isCancelled } }
            let result = await withTaskCancellationHandler(operation: { await worker.value }, onCancel: { worker.cancel() })
            if Task.isCancelled { return }
            let (snapshots, installs) = await Task.detached {
                (item.scan.flatMap { Discovery.snapshots($0.report.volume) },
                 item.app ? Discovery.installations(item.path) : nil)
            }.value
            if !Task.isCancelled, let i = index(item.path) {
                targets[i].activity = result
                targets[i].snapshots = snapshots
                targets[i].installations = installs
            }
        }
    }

    func export(_ item: Target) {
        guard !busy, item.app else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.prompt = "导出压缩副本"
        panel.message = "请选择同一卷上的目录。"
        guard panel.runModal() == .OK, let folder = panel.url else { return }
        run("导出 " + item.name, write: true) { [self] progress in
            try await single(item, folder: folder, progress: progress)
        }
    }

    func apply(_ batch: Batch) {
        guard !busy, !batch.ready.isEmpty else { return }
        let count = batch.ready.count
        run(batch.admins > 0 ? "等待系统授权" : "正在压缩", write: true) { [self] progress in
            let session = try await Task.detached(priority: .userInitiated) { try batch.authorize() }.value
            if !session.batch {
                try await single(batch.selected[0], session: session, progress: progress)
                return
            }
            let result = await batch.execute(stop: { self.stopping }) { item, offset in
                self.canStopQueue = offset < count - 1
                return try await self.process(item, session: session, prefix: "\(offset + 1)/\(count) · ", progress: progress)
            }
            await Task.detached { session.close() }.value
            batchResult = result
            showResult = true
            notice = "完成 \(result.completed) · 跳过 \(result.skipped) · 异常 \(result.issues) · 节省 " + bytes(result.saving)
            reconcileSelection()
        }
    }

    private func single(_ item: Target, folder: URL? = nil, session: Admin.Session? = nil,
                        progress: @escaping ACProgress) async throws {
        let (record, warning) = try await process(item, folder: folder, session: session, prefix: "", progress: progress)
        notice = item.name + (record.copy ? " · 副本节省 " : " · 节省 ") + bytes(record.saving)
        if let source = record.sourceSignature, source != .valid { notice += " · " + source.label }
        if item.app && !record.copy { notice += " · 原件已移入废纸篓" }
        if let warning { message = warning }
        if record.copy { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: record.path)]) }
        reconcileSelection()
    }

    private func process(_ item: Target, folder: URL? = nil, session: Admin.Session? = nil, prefix: String,
                         progress: @escaping ACProgress) async throws -> (Receipt, String?) {
        let current = token
        phase = prefix + item.name
        status = phase
        let update: (String) -> Void = { text in
            DispatchQueue.main.async {
                guard self.token == current else { return }
                self.phase = prefix + text + " · " + item.name
                self.status = self.phase
            }
        }
        let (record, warning, refreshed) = try await Task.detached(priority: .userInitiated) {
            let result = try Service.compress(item, exportTo: folder, session: session, progress: progress, phase: update)
            var issues = [result.warning].compactMap { $0 }
            do { try result.receipt.save() }
            catch { issues.append("记录保存失败：" + error.localizedDescription) }
            var refreshed: Scan?
            if !result.receipt.copy {
                do { refreshed = try Service.scan(item.path) }
                catch { issues.append("刷新失败：" + error.localizedDescription) }
            }
            return (result.receipt, issues.isEmpty ? nil : issues.joined(separator: "\n"), refreshed)
        }.value
        records.insert(record, at: 0)
        if !record.copy {
            for i in targets.indices {
                let path = targets[i].path
                if path == item.path || path.hasPrefix(item.path + "/") || item.path.hasPrefix(path + "/") {
                    targets[i].activity = nil
                    targets[i].usage = nil
                    targets[i].scan = path == item.path ? refreshed : nil
                    targets[i].failure = nil
                }
            }
        }
        return (record, warning)
    }

    func check(_ receipt: Receipt) {
        run("复查留存") { [self] progress in
            let task = Task.detached(priority: .utility) {
                try Service.scan(receipt.path, receipt: receipt, progress: progress)
            }
            let result = try await withTaskCancellationHandler(operation: { try await task.value }, onCancel: { task.cancel() })
            let percent = Double(result.remaining) / Double(max(1, receipt.saving))
            retained[receipt.id] = "留存 " + bytes(result.remaining) + "（" + percent.formatted(.percent.precision(.fractionLength(1))) + "）"
                + (result.report.errors > 0 ? " · 部分路径不可读" : "")
        }
    }
}
