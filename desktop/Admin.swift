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
        var body = stat()
        return lstat(url.path + "/Contents", &body) == 0 && body.st_mode & S_IFMT == S_IFDIR
            && body.st_uid == 0 && body.st_gid == 0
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
            case "N": error = NoSavings()
            case "A": error = Replacement.AppManagementDenied()
            case "E": error = Problem(String(line.dropFirst(2)))
            default: invalid = true
            }
        }
    }

    static func compress(_ url: URL, scan: Scan, phase: @escaping (String) -> Void) throws -> Service.Outcome {
        guard let tool, supported(url), trustedLocation(tool) else { throw Problem("未找到匹配的只读管理员工具。") }
        let path = url.path
        let r = scan.report
        var original = stat()
        guard lstat(path + "/Contents", &original) == 0, original.st_dev == r.device else {
            throw Problem("无法确认原应用身份。")
        }
        try Service.verifyDeveloperID(path)
        try Service.requireIdle(path, scan: scan)
        var output = Output(receipt: Receipt(path: path, copy: false, device: r.device, root: r.rootID))
        let log = Replacement.folder.appendingPathComponent(output.receipt.id.uuidString + ".plist")
        try FileManager.default.createDirectory(at: Replacement.folder, withIntermediateDirectories: true,
                                               attributes: [.posixPermissions: 0o700])
        phase("等待系统授权")
        let rc = ac_authorize(tool, url.lastPathComponent, r.device, r.rootID, original.st_ino) { bytes in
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
                mark.originalContents = original.st_ino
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
        if let error = output.error {
            if pending { throw RecoveryRequired(error.localizedDescription) }
            throw error
        }
        guard rc >= 0 else { throw AuthorizationStopped(timeout: rc == -2) }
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
        record.skipped = max(0, r.candidates - Int64(record.entries.count))
        let confirmed = matches(path, r.rootID) && matches(path + "/Contents", body)
            && matches(backup, id) && matches(backup + "/Contents", original.st_ino)
        let warning = confirmed && rc == 1 ? nil : "已替换，请核对原件：" + backup
        return Service.Outcome(receipt: record, report: r, warning: warning)
    }
}
