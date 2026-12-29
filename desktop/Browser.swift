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
    case size = "占用最大", saving = "节省最多", name = "名称"
}

@MainActor
final class Browser: ObservableObject {
    @Published var section: SectionID = .apps {
        didSet {
            if section != oldValue { query = ""; selection = visible.first?.path }
        }
    }
    @Published var query = ""
    @Published var order = Ordering.size
    @Published var targets: [Target] = []
    @Published var selection: String?
    @Published var records: [Receipt] = []
    @Published var retained: [UUID: String] = [:]
    @Published var message: String?
    @Published var showAppManagement = false
    @Published var notice = ""
    @Published var status = ""
    @Published var writing = false
    @Published var cataloguing = true
    @Published var pending: Target?
    private var job: Task<Void, Never>?
    private var token = UUID()
    private var phase = ""
    private var started = false
    private let defaultsKey = "chosenDirectories"

    var busy: Bool { !status.isEmpty }
    var selected: Target? {
        guard let selection else { return nil }
        return targets.first { $0.path == selection && $0.section == section }
    }
    var visible: [Target] {
        targets.filter { $0.section == section && (query.isEmpty || $0.name.localizedCaseInsensitiveContains(query)
            || $0.path.localizedCaseInsensitiveContains(query)) }.sorted { a, b in
            let x = a.scan?.report, y = b.scan?.report
            if order == .size, x?.allocated != y?.allocated { return (x?.allocated ?? -1) > (y?.allocated ?? -1) }
            if order == .saving {
                let l = a.scan?.plan == nil ? -1 : (x?.saving ?? 0)
                let r = b.scan?.plan == nil ? -1 : (y?.saving ?? 0)
                if l != r { return l > r }
            }
            return a.name.localizedStandardCompare(b.name) == .orderedAscending
        }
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
            let scan = await Task.detached(priority: .utility) { try? Service.scan(item.path) }.value
            if let i = index(item.path), targets[i].scan == nil { targets[i].scan = scan }
        }
        cataloguing = false
        if selection == nil { selection = visible.first?.path }
    }

    private func index(_ path: String) -> Int? { targets.firstIndex { $0.path == path } }
    private func saveChoices() {
        UserDefaults.standard.set(targets.filter { $0.section == .folders }.map(\.path), forKey: defaultsKey)
    }

    func open(_ url: URL) {
        do {
            let path = try Service.canonical(url).path
            guard Discovery.directory(path) else { throw Problem("请选择本地目录。") }
            if index(path) == nil {
                targets.append(Target.make(path, .folders))
                saveChoices()
            }
            let item = targets[index(path)!]
            section = item.section
            query = ""
            selection = item.path
            if !busy && item.scan == nil { scan(item) }
        } catch { message = error.localizedDescription }
    }

    func choose() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.treatsFilePackagesAsDirectories = true
        panel.prompt = "分析目录"
        if panel.runModal() == .OK, let url = panel.url { open(url) }
    }

    func remove(_ item: Target) {
        guard item.section == .folders else { return }
        targets.removeAll { $0.path == item.path }
        selection = visible.first?.path
        saveChoices()
    }

    func setPolicy(_ policy: Policy, path: String) {
        guard let i = index(path), !busy else { return }
        targets[i].policy = policy
        targets[i].scan?.plan = nil
        targets[i].scan?.groups.sort { $0.bytes > $1.bytes }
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
            job = nil
        }
    }

    func stop() {
        job?.cancel()
        status = "正在停止…"
    }

    func scan(_ item: Target, estimate: Bool = false) {
        scan([item], estimate: estimate)
    }

    func requestApp(_ item: Target) {
        guard !busy else { return }
        if item.needsAdministrator && item.scan?.plan == nil {
            scan([item], estimate: true, confirmReplacement: true)
        } else if item.needsAdministrator && (item.scan?.report.saving ?? 0) == 0 {
            message = "没有符合条件的文件。"
        } else {
            pending = item
        }
    }

    func scan(_ list: [Target], estimate: Bool, confirmReplacement: Bool = false) {
        guard !list.isEmpty else { return }
        run(estimate ? "只读试压" : "统计占用") { [self] progress in
            var failures = 0
            for (offset, item) in list.enumerated() {
                if Task.isCancelled { break }
                let prefix = list.count > 1 ? "\(offset + 1)/\(list.count) · " : ""
                let title = prefix + (estimate ? "试压 " : "分析 ") + item.name
                status = title
                let worker = Task.detached(priority: .userInitiated) {
                    try Service.scan(item.path, policy: estimate ? item.policy : nil, progress: { n, b in
                        if list.count == 1 { return progress(n, b) }
                        return !Task.isCancelled
                    })
                }
                do {
                    let scan = try await withTaskCancellationHandler(operation: { try await worker.value },
                                                                     onCancel: { worker.cancel() })
                    if let i = index(item.path) {
                        targets[i].scan = scan
                        targets[i].failure = nil
                        targets[i].usage = nil
                    }
                    if estimate && list.count == 1 && !Task.isCancelled {
                        let (snapshots, installs) = await Task.detached {
                            (Discovery.snapshots(scan.report.volume), item.app ? Discovery.installations(item.path) : nil)
                        }.value
                        if let i = index(item.path) {
                            targets[i].snapshots = snapshots
                            targets[i].installations = installs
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
            if confirmReplacement, !Task.isCancelled, let i = index(list[0].path) {
                let item = targets[i]
                if let failure = item.failure { message = failure }
                else if let r = item.scan?.report, r.errors == 0 && r.saving > 0 { pending = item }
                else { message = "没有符合条件的文件。" }
            }
            if list.count > 1 {
                notice = Task.isCancelled ? "已停止。" : "已检查 \(list.count) 项，\(failures) 项无法访问。"
            }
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
            if !Task.isCancelled, let i = index(item.path) { targets[i].activity = result }
        }
    }

    func apply(_ item: Target, export: Bool = false) {
        guard !busy else { return }
        var parent: URL?
        if export {
            let panel = NSOpenPanel()
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.canCreateDirectories = true
            panel.prompt = "导出压缩副本"
            panel.message = "请选择同一卷上的目录。"
            guard panel.runModal() == .OK, let url = panel.url else { return }
            parent = url
        }
        let folder = parent
        run("正在压缩 " + item.name, write: true) { [self] progress in
            if let i = index(item.path) { targets[i].scan?.plan = nil }
            let update: (String) -> Void = { text in
                DispatchQueue.main.async {
                    self.phase = text + " · " + item.name
                    self.status = self.phase
                }
            }
            let (outcome, saveError) = try await Task.detached(priority: .userInitiated) {
                let result: Service.Outcome
                if item.app {
                    result = try Service.compressApp(item.path, cached: item.scan, exportTo: folder,
                                                     progress: progress, phase: update)
                } else {
                    guard let scan = item.scan else { throw Problem("请先试压目录。") }
                    result = try Service.apply(item.path, scan: scan, progress: progress)
                }
                do { try result.receipt.save(); return (result, "") }
                catch { return (result, error.localizedDescription) }
            }.value
            let record = outcome.receipt
            records.insert(record, at: 0)
            let delta = bytes(record.saving)
            notice = item.name + (record.copy ? " · 副本内减少 " : " · 文件分配量减少 ") + delta
            if item.app && !record.copy { notice += " · 原件已移入废纸篓" }
            if !saveError.isEmpty { message = "已压缩，记录保存失败：\(saveError)" }
            if let warning = outcome.warning { message = item.app ? warning : "部分文件未压缩。\n" + warning }
            if record.copy {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: record.path)])
            } else if let i = index(item.path) {
                targets[i].activity = nil
                targets[i].usage = nil
                targets[i].scan = await Task.detached { try? Service.scan(item.path) }.value
            }
            if !item.app { section = .history }
        }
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
