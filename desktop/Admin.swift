import Foundation
import CryptoKit

enum Admin {
    static let systemPath = "/Library/PrivilegedHelperTools/io.github.name8102.APFSCompact.once"

    // Pin the exact executable produced alongside the GUI. Do not search
    // PATH, use a writable copy in ~/Applications, or install a sudo rule.
    static let tool: String? = {
        let info = Bundle.main.infoDictionary
        let path = info?["ACAdminTool"] as? String ?? systemPath
        guard let digest = info?["ACAdminSHA256"] as? String,
              trustedLocation(path), let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
              SHA256.hash(data: data).map({ String(format: "%02x", $0) }).joined() == digest else { return nil }
        return path
    }()

    static func trustedLocation(_ path: String) -> Bool {
        guard path == systemPath || path.range(of: #"^/nix/store/[0-9a-z]{32}-apfs-compact-once/apfs-compact-once$"#,
                                               options: .regularExpression) != nil else { return false }
        var prefix = ""
        for part in path.split(separator: "/") {
            prefix += "/" + part
            var st = stat()
            guard lstat(prefix, &st) == 0, st.st_uid == 0,
                  st.st_mode & S_IFMT == (prefix == path ? S_IFREG : S_IFDIR),
                  st.st_mode & 0o022 == 0 || (prefix == "/nix/store" && st.st_mode & S_ISVTX != 0) else { return false }
        }
        return access(path, X_OK) == 0
    }

    static func supported(_ url: URL) -> Bool {
        guard url.deletingLastPathComponent().path == "/Applications",
              url.lastPathComponent.hasSuffix(".app"), tool != nil else { return false }
        var root = stat(), body = stat()
        return lstat(url.path, &root) == 0 && root.st_mode & S_IFMT == S_IFDIR
            && root.st_uid == 0 && root.st_gid == 0
            && lstat(url.path + "/Contents", &body) == 0 && body.st_mode & S_IFMT == S_IFDIR
            && body.st_uid == 0 && body.st_gid == 0
    }

    // Capture both directory identities before confirmation, including for
    // apps whose previous updates preserved the outer wrapper.
    struct Request: Equatable {
        let name: String
        let device: Int32
        let root, contents: UInt64

        init?(_ url: URL, _ r: ACReport) {
            var body = stat()
            guard url.deletingLastPathComponent().path == "/Applications",
                  url.lastPathComponent.hasSuffix(".app"), r.bundle,
                  lstat(url.path + "/Contents", &body) == 0, body.st_dev == r.device,
                  body.st_mode & S_IFMT == S_IFDIR, body.st_uid == 0, body.st_gid == 0 else { return nil }
            name = url.lastPathComponent
            device = r.device
            root = r.rootID
            contents = body.st_ino
        }
    }

    // One session per confirmed selection. Wait for Ready before starting
    // even a user-owned item. Only run() can send an index to the worker.
    final class Session {
        private let requests: [Request]
        let batch: Bool
        private var handle: OpaquePointer?

        init(_ requests: [Request], batch: Bool) {
            self.requests = requests
            self.batch = batch
        }

        func authorize() throws {
            guard !requests.isEmpty else { return }
            guard handle == nil, let tool, trustedLocation(tool) else { throw Problem("未找到匹配的只读管理员工具。") }
            guard let session = ac_admin_create(tool, batch) else { throw Problem("无法创建授权会话。") }
            handle = session
            for entry in requests {
                guard ac_admin_add(session, entry.name, entry.device, entry.root, entry.contents) else {
                    throw Problem("授权清单过长，请拆分批次。")
                }
            }
            let rc = ac_admin_start(session)
            guard rc == 1 else { throw AuthorizationStopped(timeout: rc == -2) }
        }

        func run(_ request: Request, event: @escaping (UnsafePointer<CChar>?) -> Void) throws -> Int32 {
            guard let handle, let i = requests.firstIndex(of: request) else {
                throw Problem("应用已变化，请刷新列表。")
            }
            return ac_admin_run(handle, UInt32(i + 1), event)
        }

        func close() {
            if let handle { ac_admin_close(handle); self.handle = nil }
        }
        deinit { close() }
    }

    struct Output {
        var receipt: Receipt
        var stage: String?
        var backupID: UInt64?
        var error: Error?
        var invalid = false

        mutating func accept(_ line: String) {
            let fields = line.split(separator: " ")
            switch fields.first {
            case "S":
                guard fields.count == 4, stage == nil,
                      fields[1].range(of: #"^/private/var/tmp/\.apfs-exchange-[A-Za-z0-9]{8}$"#,
                                      options: .regularExpression) != nil,
                      let backup = UInt64(fields[2]), let content = UInt64(fields[3]) else { invalid = true; return }
                stage = String(fields[1])
                backupID = backup
                receipt.contentsID = content
            case "M":
                guard stage != nil, fields.count == 7, let inode = UInt64(fields[1]), let size = Int64(fields[2]),
                      let sec = Int64(fields[3]), let ns = Int64(fields[4]), let blocks = Int64(fields[5]),
                      let saved = Int64(fields[6]), saved > 0 else { invalid = true; return }
                receipt.entries[Mark(inode: inode, size: size, seconds: sec, nanos: ns, blocks: blocks)] = saved
            case "T":
                receipt.originalInTrash = String(line.dropFirst(2))
            case "K": error = AlreadyCompressed()
            case "N": error = NoSavings()
            case "A": error = Replacement.AppManagementDenied()
            case "F": error = RecoveryRequired(String(line.dropFirst(2)))
            case "E": error = Problem(String(line.dropFirst(2)))
            default: invalid = true
            }
        }
    }

    static func compress(_ url: URL, scan: Scan, session: Session, phase: @escaping (String) -> Void) throws -> Service.Outcome {
        let path = url.path
        let r = scan.report
        guard let request = Request(url, r) else {
            throw Problem("无法确认原应用身份。")
        }
        try Service.preflightDeveloperID(path)
        var output = Output(receipt: Receipt(path: path, copy: false, device: r.device, root: r.rootID))
        let log = Replacement.folder.appendingPathComponent(output.receipt.id.uuidString + ".plist")
        try FileManager.default.createDirectory(at: Replacement.folder, withIntermediateDirectories: true,
                                               attributes: [.posixPermissions: 0o700])
        let rc = try session.run(request) { bytes in
            guard let bytes, var line = String(validatingCString: bytes), line.last == "\n" else {
                output.invalid = true
                return
            }
            line.removeLast()
            if line.hasPrefix("P ") { phase(String(line.dropFirst(2))); return }
            output.accept(line)
            if line.hasPrefix("S "), let stage = output.stage, let id = output.backupID, let body = output.receipt.contentsID {
                var mark = ACReport()
                mark.rootID = id
                mark.device = r.device
                mark.originalContents = request.contents
                mark.compressedContents = body
                let journal = Replacement(source: path, backup: stage + "/" + url.lastPathComponent,
                                          originalID: r.rootID, report: mark)
                // The worker also persists its own root-owned journal before exchange.
                try? PropertyListEncoder().encode(journal).write(to: log, options: .atomic)
            }
        }
        let stage = output.stage
        let pending = stage.map { FileManager.default.fileExists(atPath: $0) } ?? false
        if !pending { try? FileManager.default.removeItem(at: log) }
        if let error = output.error, rc == 1 && !output.invalid {
            if pending { throw RecoveryRequired(error.localizedDescription) }
            throw error
        }
        var record = output.receipt
        guard !output.invalid, let backup = record.originalInTrash, !record.entries.isEmpty,
              let id = output.backupID, let body = record.contentsID else {
            throw RecoveryRequired("未收到完整的替换结果。请检查安装位置、废纸篓" + (pending ? "和暂存目录：" + (stage ?? "") : "。"))
        }
        func matches(_ path: String, _ inode: UInt64) -> Bool {
            var st = stat()
            return lstat(path, &st) == 0 && st.st_dev == r.device && st.st_ino == inode
                && st.st_uid == 0 && st.st_gid == 0 && st.st_mode & S_IFMT == S_IFDIR
        }
        record.beforeBytes = r.allocated
        record.sourceSignature = .valid
        record.skipped = max(0, r.candidates - Int64(record.entries.count))
        let confirmed = matches(path, r.rootID) && matches(path + "/Contents", body)
            && matches(backup, id) && matches(backup + "/Contents", request.contents)
        let warning = confirmed && rc == 1 ? nil : "已替换，请核对原件：" + backup
        return Service.Outcome(receipt: record, report: r, warning: warning)
    }
}
