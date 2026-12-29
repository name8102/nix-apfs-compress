import Foundation

struct NoSavings: LocalizedError {
    var errorDescription: String? { "没有符合条件且能节省至少 10% 的文件。" }
}

struct AlreadyCompressed: LocalizedError {
    var errorDescription: String? { "已压缩" }
}

struct AuthorizationStopped: LocalizedError {
    let timeout: Bool
    var errorDescription: String? { timeout ? "授权超时。" : "授权未完成。" }
}

enum CompressionFilter: String, CaseIterable {
    case all = "全部状态", compressed = "已压缩", plain = "未压缩", unknown = "未统计"

    func matches(_ target: Target) -> Bool {
        switch self {
        case .all: true
        case .compressed: (target.scan?.report.compressed ?? 0) > 0
        case .plain: target.scan?.report.compressed == 0 && target.scan?.report.errors == 0
        case .unknown: target.scan == nil || (target.scan?.report.errors ?? 0) > 0
        }
    }
}

extension ACReport {
    var fraction: Double { Double(saving) / max(1, Double(allocated) + Double(saving)) }
}

extension Target {
    var restriction: String? {
        guard let report = scan?.report else { return failure ?? "未统计" }
        if app { return replacementRestriction ?? (report.errors > 0 ? "部分文件无法读取" : nil) }
        return report.canWrite ? nil : "仅分析"
    }
}

// A parent inventory already includes its descendants. Only count the
// outermost scanned roots; never infer current savings from past receipts.
struct Totals {
    var measured = 0, compressed = 0, overlapping = 0, incomplete = 0
    var files: Int64 = 0, compressedFiles: Int64 = 0, allocated: Int64 = 0, saving: Int64 = 0
    var fraction: Double { Double(saving) / max(1, Double(allocated) + Double(saving)) }

    init(_ items: [Target]) {
        var roots = Set<String>(), identities = Set<Identity>()
        for item in items.sorted(by: { $0.path.utf8.count < $1.path.utf8.count }) {
            guard let r = item.scan?.report else { continue }
            let key = Identity(device: r.device, inode: r.rootID)
            if !identities.insert(key).inserted || item.path.indices.contains(where: {
                item.path[$0] == "/" && roots.contains(String(item.path[..<$0]))
            }) {
                overlapping += 1
                continue
            }
            roots.insert(item.path)
            measured += 1
            if r.errors + r.skipped > 0 { incomplete += 1 }
            if r.compressed > 0 { compressed += 1 }
            files += r.files
            compressedFiles += r.compressed
            allocated += r.allocated
            saving += r.saving
        }
    }

    private struct Identity: Hashable { let device: Int32; let inode: UInt64 }
}

struct Batch: Identifiable {
    let id = UUID()
    let selected: [Target]
    let requests: [Admin.Request]

    init(selected: [Target]) {
        self.selected = selected
        requests = selected.compactMap { item in
            guard item.needsAdministrator, Self.skipReason(item, multi: selected.count > 1) == nil,
                  let scan = item.scan else { return nil }
            return Admin.Request(URL(fileURLWithPath: item.path), scan.report)
        }
    }

    func skipReason(_ item: Target) -> String? {
        Self.skipReason(item, multi: selected.count > 1)
    }

    private static func skipReason(_ item: Target, multi: Bool) -> String? {
        if multi && item.app && CompressionFilter.compressed.matches(item) {
            return AlreadyCompressed().localizedDescription
        }
        return item.restriction
    }
    var ready: [Target] { selected.filter { skipReason($0) == nil } }
    var admins: Int { ready.filter(\.needsAdministrator).count }

    func authorize() throws -> Admin.Session {
        guard requests.count == admins else { throw Problem("应用已变化，请刷新列表。") }
        let session = Admin.Session(requests, batch: selected.count > 1)
        try session.authorize()
        return session
    }

    struct Entry: Identifiable {
        let item: Target
        let receipt: Receipt?
        let reason: String?
        let skipped: Bool
        var id: String { item.id }
    }

    struct Result: Identifiable {
        let id = UUID()
        var entries = [Entry]()
        var completed: Int { entries.filter { $0.receipt != nil && $0.reason == nil }.count }
        var skipped: Int { entries.filter(\.skipped).count }
        var issues: Int { entries.count - completed - skipped }
        var saving: Int64 { entries.reduce(0) { $0 + ($1.receipt?.saving ?? 0) } }
    }

    // Do not reorder a mixed queue, implicitly export an unsupported app, or
    // advance past a system denial. A stop never interrupts an exchange.
    @MainActor
    func execute(stop: () -> Bool,
                 operation: (Target, Int) async throws -> (Receipt, String?)) async -> Result {
        var report = Result()
        var halted = false
        var offset = 0
        for item in selected {
            let reason = halted || stop() ? "未开始" : skipReason(item)
            if let reason {
                report.entries.append(Entry(item: item, receipt: nil, reason: reason, skipped: true))
                continue
            }
            defer { offset += 1 }
            do {
                let (receipt, warning) = try await operation(item, offset)
                report.entries.append(Entry(item: item, receipt: receipt, reason: warning, skipped: false))
                if warning != nil { halted = true }
            } catch {
                let denied = error is Replacement.AppManagementDenied
                let reason = denied ? "请在「App 管理」中允许 APFS Compact。" : error.localizedDescription
                report.entries.append(Entry(item: item, receipt: nil, reason: reason, skipped: error is NoSavings || error is AlreadyCompressed))
                if denied || error is AuthorizationStopped || error is RecoveryRequired { halted = true }
            }
        }
        return report
    }
}
