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
        let ok = ac_scan(path, plan?.ptr, Int32(policy?.days ?? 0), policy?.writable ?? false, &report, progress,
            { name, bytes, saving in
                if let name, let key = String(validatingCString: name), bytes > 0 {
                    groups.append(Group(id: key, bytes: bytes, saving: saving))
                }
            }, { inode, size, sec, ns, blocks, _ in
                guard let receipt else { return }
                let key = Mark(inode: inode, size: size, seconds: sec, nanos: ns, blocks: blocks)
                remaining += receipt.entries[key] ?? 0
            })
        guard ok else { throw Problem(report.errorText) }
        if let receipt, receipt.device != report.device || receipt.root != report.rootID {
            throw Problem("目录已被替换或卷身份不同，无法核实旧记录。")
        }
        groups.sort { $0.saving == $1.saving ? $0.bytes > $1.bytes : $0.saving > $1.saving }
        return Scan(report: report, groups: groups, plan: plan, remaining: remaining)
    }

    static func output(_ tool: String, _ arguments: [String]) throws -> Data {
        let process = Process(), pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: tool)
        process.arguments = arguments
        process.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "en_US.UTF-8"]
        process.currentDirectoryURL = URL(fileURLWithPath: "/")
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw Problem(String(decoding: data.prefix(500), as: UTF8.self))
        }
        return data
    }

    struct Usage {
        var open = Set<String>()
        var writable = Set<String>()
        var example: String? { writable.sorted().first ?? open.sorted().first }
    }

    // A snapshot cannot prevent a subsequent open; the user must stop writers.
    static func usage(_ path: String, scan: Scan? = nil) throws -> Usage {
        let data = try output("/usr/sbin/lsof", ["-nP", "-F0fanDi", "-u", String(geteuid())])
        var result = Usage()
        var checked = false, write = false
        var device: UInt32?
        var inodes: [UInt64] = []
        for field in data.split(separator: 0) {
            let value = field.drop(while: { $0 == 10 })
            guard let tag = value.first else { continue }
            let text = value.dropFirst()
            switch tag {
            case 102: // f: new descriptor
                write = false
                device = nil
            case 97: // a: w or u (read/write); missing access is unknown
                write = text.first == 119 || text.first == 117
            case 68: // D: hex st_dev
                device = UInt32(String(decoding: text.dropFirst(2), as: UTF8.self), radix: 16)
            case 105: // i
                if let scan, device == UInt32(bitPattern: scan.report.device),
                   let inode = UInt64(String(decoding: text, as: UTF8.self)) { inodes.append(inode) }
            case 110 where text.first == 47: // n: absolute path
                checked = true
                let name = String(decoding: text, as: UTF8.self)
                if name == path || name.hasPrefix(path + "/") {
                    result.open.insert(name)
                    if write { result.writable.insert(name) }
                }
            default: break
            }
        }
        guard checked, !String(decoding: data, as: UTF8.self).contains("lsof: WARNING:") else {
            throw Problem("未能核对当前用户打开的文件，已停止检查。")
        }
        if let plan = scan?.plan, ac_busy(plan.ptr, inodes, Int32(inodes.count)) {
            throw Problem("仍有进程打开了试压清单中的文件。请退出相关程序后重试。")
        }
        return result
    }

    static func requireIdle(_ path: String, scan: Scan? = nil) throws {
        if let name = try usage(path, scan: scan).example {
            throw Problem("仍有进程在使用目录中的文件。请退出相关程序后重新试压。\n" + name)
        }
    }

    static func verify(_ path: String) throws {
        do { _ = try output("/usr/bin/codesign", ["--verify", "--deep", "--strict", "--all-architectures", path]) }
        catch { throw Problem("签名校验失败，未交付副本。\n" + error.localizedDescription) }
    }

    struct Outcome {
        let receipt: Receipt
        let report: ACReport
        let warning: String?
    }

    static func apply(_ source: String, scan: Scan, parent: URL? = nil,
                      progress: @escaping ACProgress = { _, _ in true }) throws -> Outcome {
        guard let plan = scan.plan, scan.report.saving > 0, scan.report.bundle == (parent != nil)
            else { throw Problem("请先试压当前选择。") }
        let fm = FileManager.default
        var stage: URL?
        var created = stat()
        defer {
            var current = stat()
            if let stage, lstat(stage.path, &current) == 0,
               current.st_dev == created.st_dev, current.st_ino == created.st_ino {
                try? fm.removeItem(at: stage)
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
            else { throw Problem("请选择同一 APFS 卷上的独立目录，不能放在应用包内。") }
            guard !fm.fileExists(atPath: target.path) else { throw Problem("目标下已有同名应用。请另选文件夹，不会覆盖原件。") }
            try verify(source)
            let work = dir.appendingPathComponent(".apfs-export-" + UUID().uuidString, isDirectory: true)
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
        var receipt = Receipt(path: destination, copy: copy != nil)
        var r = ACReport()
        let ok = ac_apply(source, plan.ptr, copy, &r, progress) { ino, size, sec, ns, blocks, saving in
            receipt.entries[Mark(inode: ino, size: size, seconds: sec, nanos: ns, blocks: blocks)] = saving
        }
        if !ok && (copy != nil || receipt.entries.isEmpty) { throw Problem(r.errorText) }
        guard !receipt.entries.isEmpty else {
            throw Problem("未替换文件。文件可能已变化、被占用、标签不兼容或实际节省不足 10%。")
        }
        if let copy {
            try verify(copy)
            guard renamex_np(copy, destination, UInt32(RENAME_EXCL)) == 0 else {
                throw Problem("无法交付副本：\(String(cString: strerror(errno)))。未覆盖任何已有目标。")
            }
        }
        receipt.skipped = max(0, scan.report.candidates - Int64(receipt.entries.count))
        receipt.device = r.device
        receipt.root = r.rootID
        return Outcome(receipt: receipt, report: r, warning: ok ? nil : r.errorText)
    }
}
