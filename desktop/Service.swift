import Foundation

struct Problem: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

extension ACReport {
    var errorText: String { withUnsafeBytes(of: failure) { String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self) } }
    var volume: String { withUnsafeBytes(of: mount) { String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self) } }
}

struct Policy: Equatable {
    var days = 30
    var writable = false
}

final class Plan {
    let ptr = ac_plan()!
    deinit { ac_release(ptr) }
}

struct Group: Identifiable {
    let id: String
    let bytes, saving: Int64
}

struct Scan {
    var report = ACReport()
    var groups: [Group] = []
    var plan: Plan?
    var remaining: Int64 = 0
}

struct Mark: Codable, Hashable {
    let inode: UInt64
    let size, seconds, nanos, blocks: Int64
}

// Only completed exchanges are recorded. A receipt is evidence, never a plan.
struct Receipt: Codable, Identifiable {
    var id = UUID()
    var date = Date()
    let path: String
    let copy: Bool
    var device: Int32 = 0
    var root: UInt64 = 0
    var contentsID: UInt64?
    var originalInTrash: String?
    var beforeBytes: Int64?
    var sourceSignature: SourceSignature?
    var skipped: Int64 = 0
    var entries = [Mark: Int64]()
    var saving: Int64 { entries.values.reduce(0, +) }
    static var folder: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("APFS Compact/Receipts", isDirectory: true)
    }
    func save(in folder: URL = Self.folder) throws {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let encoder = PropertyListEncoder()
        encoder.outputFormat = .binary
        try encoder.encode(self).write(to: folder.appendingPathComponent(id.uuidString + ".plist"), options: .atomic)
    }
    static func load(from folder: URL = Self.folder) -> [Self] {
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
        return files.filter { $0.pathExtension == "plist" }.compactMap {
            try? PropertyListDecoder().decode(Self.self, from: Data(contentsOf: $0))
        }.sorted { $0.date > $1.date }
    }
}

enum Service {
    static func canonical(_ url: URL) throws -> URL {
        guard let resolved = realpath(url.path, nil) else { throw Problem("无法访问目录：" + url.path) }
        defer { free(resolved) }
        return URL(fileURLWithFileSystemRepresentation: resolved, isDirectory: true, relativeTo: nil)
    }

    static func scan(_ path: String, policy: Policy? = nil, receipt: Receipt? = nil,
                     progress: @escaping ACProgress = { _, _ in true }) throws -> Scan {
        let plan = policy.map { _ in Plan() }
        var report = ACReport()
        var groups: [Group] = []
        var remaining: Int64 = 0
        let recorded = receipt.map { Dictionary(grouping: $0.entries, by: { $0.key.inode }) }
        let ok = ac_scan(path, plan?.ptr, Int32(policy?.days ?? 0), policy?.writable ?? false, &report, progress,
            { name, bytes, saving in
                if let name, let key = String(validatingCString: name), bytes > 0 || saving > 0 {
                    groups.append(Group(id: key, bytes: bytes, saving: saving))
                }
            }, { inode, size, sec, ns, blocks, _ in
                // APFS may report fewer blocks later for the same compressed
                // file. Credit at most the original saving, never that extra drop.
                guard let matches = recorded?[inode], matches.count == 1, let entry = matches.first,
                      entry.key.size == size, entry.key.seconds == sec, entry.key.nanos == ns,
                      blocks <= entry.key.blocks else { return }
                remaining += entry.value
            })
        guard ok else { throw Problem(report.errorText) }
        if let receipt, receipt.device != report.device || receipt.root != report.rootID {
            throw Problem("目录已被替换或卷身份不同，无法核实旧记录。")
        }
        if let id = receipt?.contentsID {
            var content = stat()
            guard lstat(path + "/Contents", &content) == 0, content.st_dev == report.device,
                  content.st_ino == id, content.st_mode & S_IFMT == S_IFDIR else {
                throw Problem("应用内容目录已被替换，无法核实旧记录。")
            }
        }
        groups.sort { $0.bytes > $1.bytes }
        return Scan(report: report, groups: groups, plan: plan, remaining: remaining)
    }

    static func output(_ tool: String, _ arguments: [String]) throws -> Data {
        let result = try launch(tool, arguments)()
        guard result.status == 0 else { throw Problem(String(decoding: result.data.prefix(500), as: UTF8.self)) }
        return result.data
    }

    private static func launch(_ tool: String, _ arguments: [String]) throws -> () throws -> (status: Int32, data: Data) {
        let process = Process(), pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: tool)
        process.arguments = arguments
        process.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "en_US.UTF-8"]
        process.currentDirectoryURL = URL(fileURLWithPath: "/")
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        return {
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            guard process.terminationReason == .exit else {
                let name = URL(fileURLWithPath: tool).lastPathComponent
                throw Problem("\(name) 意外终止（信号 \(process.terminationStatus)）。")
            }
            return (process.terminationStatus, data)
        }
    }

    struct Usage {
        var open = Set<String>()
        var processes = Set<String>()
        var owners: String { processes.sorted().prefix(4).joined(separator: "、") }
        var writable = Set<String>()
        var blocking = Set<String>()
        var example: String? { writable.sorted().first ?? blocking.sorted().first ?? open.sorted().first }
    }

    // A snapshot cannot prevent a subsequent open; the user must stop writers.
    static func usage(_ path: String, scan: Scan? = nil, replacing: Bool = false) throws -> Usage {
        let data = try output("/usr/sbin/lsof", ["-nP", "-F0pcfanDi", "-u", String(geteuid())])
        var result = Usage()
        var checked = false, write = false
        var process = ""
        var pid: Int32 = 0
        var mapped = false, added = false, readOnly = false
        var inode: UInt64?
        var device: UInt32?
        var inodes: [UInt64] = []
        for field in data.split(separator: 0) {
            let value = field.drop(while: { $0 == 10 })
            guard let tag = value.first else { continue }
            let text = value.dropFirst()
            switch tag {
            case 112: // p: process ID
                pid = Int32(String(decoding: text, as: UTF8.self)) ?? 0
            case 99: // c: process name
                process = String(decoding: text, as: UTF8.self)
            case 102: // f: new descriptor
                mapped = text.elementsEqual("txt".utf8)
                added = false
                readOnly = false
                inode = nil
                write = false
                device = nil
            case 97: // a: w or u (read/write); missing access is unknown
                readOnly = text.first == 114
                write = text.first == 119 || text.first == 117
            case 68: // D: hex st_dev
                device = UInt32(String(decoding: text.dropFirst(2), as: UTF8.self), radix: 16)
            case 105: // i
                inode = UInt64(String(decoding: text, as: UTF8.self))
                if let scan, device == UInt32(bitPattern: scan.report.device), let inode {
                    inodes.append(inode)
                    added = true
                }
            case 110 where text.first == 47: // n: absolute path
                checked = true
                let name = String(decoding: text, as: UTF8.self)
                if name == path || name.hasPrefix(path + "/") {
                    if path.lowercased().hasSuffix(".app"), !write, let device, let inode,
                       ac_passive(pid, path, name, device, inode, mapped, readOnly) {
                        if added { inodes.removeLast() }
                        if replacing { continue }
                    } else {
                        result.blocking.insert(name)
                    }
                    result.open.insert(name)
                    if !process.isEmpty { result.processes.insert(process) }
                    if write { result.writable.insert(name) }
                }
            default: break
            }
        }
        guard checked, !String(decoding: data, as: UTF8.self).contains("lsof: WARNING:") else {
            throw Problem("无法核实当前占用。")
        }
        if result.open.isEmpty, let plan = scan?.plan, ac_busy(plan.ptr, inodes, Int32(inodes.count)) {
            throw Problem("压缩清单中的文件仍被占用。")
        }
        return result
    }

    static func requireIdle(_ path: String, scan: Scan? = nil) throws {
        let snapshot = try usage(path, scan: scan, replacing: path.lowercased().hasSuffix(".app"))
        if let name = snapshot.example {
            let owners = snapshot.owners.isEmpty ? "相关进程" : snapshot.owners
            throw Problem("\(owners) 仍在使用文件或无法确认只读。\n" + name)
        }
    }

    static func beginSignatureCheck(_ path: String) throws -> () throws -> SignatureState {
        let wait = try launch("/usr/bin/codesign", ["--verify", "--deep", "--strict", "--all-architectures", path])
        return {
            let result = try wait()
            if result.status == 0 { return .valid }
            guard result.status == 1 else { throw Problem("签名检查未正常完成。") }
            return try SignatureState.diagnose(path)
        }
    }

    static func verify(_ path: String, matching original: SignatureState = .valid) throws {
        try original.requireMatch(beginSignatureCheck(path)())
    }

    // Reject unsupported signers before requesting work. The privileged worker
    // independently checks the full bundle before touching any of its files.
    static func preflightDeveloperID(_ path: String) throws {
        do {
            _ = try output("/usr/bin/codesign", ["--verify", "--ignore-resources", "--all-architectures",
                "-R=anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists", path])
        } catch { throw Problem("需有效的 Developer ID 签名。可改用「导出压缩副本」。") }
    }

    struct Outcome {
        let receipt: Receipt
        let report: ACReport
        let warning: String?
    }

    enum Destination {
        case files
        case export(URL)
        case replaceApp
    }

    static func replacementRestriction(_ url: URL, owner: uid_t) -> String? {
        if owner == 0 && Admin.supported(url) { return nil }
        if owner != geteuid() {
            let who = owner == 0 ? "管理员（root）" : "其他用户"
            return "应用属于" + who + "，仅可导出副本。"
        }
        let parent = url.deletingLastPathComponent()
        guard FileManager.default.isWritableFile(atPath: parent.path),
              !parent.pathComponents.contains(where: { $0.lowercased().hasSuffix(".app") }),
              url.path != Bundle.main.bundlePath else {
            return "无法原位替换，仅可导出副本。"
        }
        return nil
    }

    static func compressApp(_ source: String, cached: Scan?, exportTo: URL? = nil, session: Admin.Session? = nil,
                            progress: @escaping ACProgress = { _, _ in true },
                            phase: @escaping (String) -> Void = { _ in },
                            recycle: (URL) throws -> URL? = Replacement.trash) throws -> Outcome {
        let url = URL(fileURLWithPath: source)
        guard url.pathExtension.lowercased() == "app", try canonical(url).path == source else {
            throw Problem("请选择应用本身，而非符号链接。")
        }
        var original = stat()
        guard lstat(source, &original) == 0, original.st_mode & S_IFMT == S_IFDIR else {
            throw Problem("找不到所选应用。")
        }
        if let cached, original.st_dev != cached.report.device || original.st_ino != cached.report.rootID {
            throw Problem("所选应用已更换，请刷新列表。")
        }
        if exportTo == nil {
            if let reason = replacementRestriction(url, owner: original.st_uid) { throw Problem(reason) }
        }
        let prepared: Scan
        if let cached, cached.plan != nil, session?.batch != true { prepared = cached }
        else {
            phase("检查文件")
            prepared = try scan(source, policy: Policy(), progress: progress)
        }
        guard prepared.report.rootID == original.st_ino, prepared.report.device == original.st_dev,
              prepared.report.bundle, prepared.report.errors == 0 else { throw Problem("应用已变化或有文件无法读取。") }
        if session?.batch == true && prepared.report.compressed > 0 { throw AlreadyCompressed() }
        guard prepared.report.candidates > 0 else { throw NoSavings() }
        if exportTo == nil {
            phase("检查应用占用")
            try requireIdle(source, scan: prepared)
            if original.st_uid == 0 {
                guard let session else { throw AuthorizationStopped(timeout: false) }
                return try Admin.compress(url, scan: prepared, session: session, phase: phase)
            }
        }
        return try apply(source, scan: prepared, destination: exportTo.map(Destination.export) ?? .replaceApp,
                         progress: progress, phase: phase, recycle: recycle)
    }

    static func compress(_ item: Target, exportTo: URL? = nil, session: Admin.Session? = nil,
                         progress: @escaping ACProgress = { _, _ in true },
                         phase: @escaping (String) -> Void = { _ in }) throws -> Outcome {
        if item.app {
            var st = stat()
            if exportTo == nil && (lstat(item.path, &st) != 0 || (st.st_uid == 0) != item.needsAdministrator) {
                throw Problem("应用属主已变更，请刷新列表。")
            }
            return try compressApp(item.path, cached: item.scan, exportTo: exportTo, session: session, progress: progress, phase: phase)
        }
        phase("检查文件")
        let plan = try scan(item.path, policy: item.policy, progress: progress)
        guard let old = item.scan?.report, old.device == plan.report.device, old.rootID == plan.report.rootID,
              old.canWrite && plan.report.canWrite && !plan.report.bundle && exportTo == nil else {
            throw Problem("目录身份或权限已变化，请刷新后重试。")
        }
        phase("压缩文件")
        return try apply(item.path, scan: plan, progress: progress)
    }

    static func apply(_ source: String, scan: Scan, destination action: Destination = .files,
                      progress: @escaping ACProgress = { _, _ in true },
                      phase: @escaping (String) -> Void = { _ in },
                      recycle: (URL) throws -> URL? = Replacement.trash) throws -> Outcome {
        let parent: URL?
        let installing: Bool
        switch action {
        case .files: parent = nil; installing = false
        case .export(let dir): parent = dir; installing = false
        case .replaceApp: parent = URL(fileURLWithPath: source).deletingLastPathComponent(); installing = true
        }
        guard let plan = scan.plan, scan.report.bundle == (parent != nil)
            else { throw Problem("压缩清单无效。") }
        guard scan.report.candidates > 0 else { throw NoSavings() }
        let fm = FileManager.default
        var canDiscard = true
        var stage: URL?
        var created = stat()
        defer {
            var current = stat()
            if let stage, lstat(stage.path, &current) == 0,
               current.st_dev == created.st_dev, current.st_ino == created.st_ino {
                if canDiscard { try? fm.removeItem(at: stage) }
                else { _ = rmdir(stage.path) }
            }
        }
        var copy: String?
        var destination = source
        if let parent {
            let dir = try canonical(parent)
            let file = URL(fileURLWithPath: source)
            let target = dir.appendingPathComponent(file.lastPathComponent)
            let attrs = try fm.attributesOfItem(atPath: dir.path)
            guard (attrs[.systemNumber] as? NSNumber)?.int32Value == scan.report.device,
                  dir.path != source, !dir.path.hasPrefix(source + "/"),
                  !dir.pathComponents.contains(where: { $0.lowercased().hasSuffix(".app") })
            else { throw Problem("请选择同卷、应用包外的目录。") }
            guard installing || !fm.fileExists(atPath: target.path) else { throw Problem("已有同名应用，请另选目录。") }
            phase("制作压缩副本")
            let prefix = installing ? ".apfs-exchange-" : ".apfs-export-"
            let work = dir.appendingPathComponent(prefix + UUID().uuidString, isDirectory: true)
            try fm.createDirectory(at: work, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
            guard lstat(work.path, &created) == 0, created.st_uid == geteuid(),
                  created.st_mode & S_IFMT == S_IFDIR, created.st_mode & 0o777 == 0o700
            else { throw Problem("无法确认暂存目录权限，请检查 " + work.path) }
            stage = work
            copy = work.appendingPathComponent(file.lastPathComponent).path
            destination = target.path
        } else {
            guard scan.report.canWrite else { throw Problem("该目录仅限分析。") }
            try requireIdle(source, scan: scan)
        }
        var receipt = Receipt(path: destination, copy: copy != nil && !installing)
        var r = ACReport()
        // Only a disposable private tree is written until both checks pass.
        // Wait before considering either export or exchange (also on failure).
        let signature = try copy.map { _ in try beginSignatureCheck(source) }
        let ok = ac_apply(source, plan.ptr, copy, installing, &r, progress) { ino, size, sec, ns, blocks, saving in
            receipt.entries[Mark(inode: ino, size: size, seconds: sec, nanos: ns, blocks: blocks)] = saving
        }
        let original = try signature?()
        receipt.sourceSignature = original?.status
        if !ok && (copy != nil || receipt.entries.isEmpty) { throw Problem(r.errorText) }
        guard !receipt.entries.isEmpty else {
            throw NoSavings()
        }
        if let copy, let original {
            // An existing defect is evidence, never permission to bypass
            // verification. Even exports then require two fully user-owned
            // trees, matching bytes, links, ACLs, xattrs and file identities.
            if installing || original != .valid {
                phase("比对全部文件、权限和安全标签")
                if !installing {
                    var owner = stat()
                    guard lstat(source, &owner) == 0, owner.st_uid == geteuid() else {
                        throw Problem("非本人所有的应用必须通过严格签名校验。")
                    }
                }
                let preserve = try installing && Replacement.preserveRoot(source)
                guard r.errors == 0, ac_compare(source, copy, plan.ptr, preserve, &r) else {
                    throw Problem(r.errorText.isEmpty ? "副本有文件无法读取，原应用未动。" : r.errorText)
                }
            }
            if installing {
                try requireIdle(source, scan: scan)
                phase("原路径替换并复核")
                let exchange = Replacement(source: source, backup: copy, originalID: scan.report.rootID, report: r)
                receipt.contentsID = exchange.contents?.compressed
                r.rootID = exchange.installedID
                receipt.originalInTrash = try exchange.exchange(plan: plan, signature: original, canDiscard: &canDiscard, recycle: recycle)
            } else {
                phase("校验副本签名")
                try verify(copy, matching: original)
                if original != .valid {
                    var guardReport = ACReport()
                    guard ac_recheck(source, copy, plan.ptr, ACBefore, &guardReport) else {
                        throw Problem(guardReport.errorText)
                    }
                }
                guard renamex_np(copy, destination, UInt32(RENAME_EXCL)) == 0 else {
                    throw Problem("导出失败：\(String(cString: strerror(errno)))")
                }
            }
        }
        receipt.beforeBytes = scan.report.allocated
        receipt.skipped = max(0, scan.report.candidates - Int64(receipt.entries.count))
        receipt.device = r.device
        receipt.root = r.rootID
        return Outcome(receipt: receipt, report: r, warning: ok ? nil : r.errorText)
    }
}
