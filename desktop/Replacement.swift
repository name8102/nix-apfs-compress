import Foundation

struct RecoveryRequired: LocalizedError {
    let errorDescription: String?
    init(_ detail: String) { errorDescription = detail }
}

// Journal entries are hints for the owner after interruption, never authority
// to rename or delete anything. Neither side is automatically "cleaned up".
struct Replacement: Codable {
    struct AppManagementDenied: Error {}

    let source: String
    let backup: String
    let originalID: UInt64
    let compressedID: UInt64
    let device: Int32
    struct Contents: Codable {
        let original, compressed: UInt64
    }
    let contents: Contents?

    init(source: String, backup: String, originalID: UInt64, report: ACReport) {
        self.source = source
        self.backup = backup
        self.originalID = originalID
        compressedID = report.rootID
        device = report.device
        contents = report.originalContents == 0 ? nil :
            Contents(original: report.originalContents, compressed: report.compressedContents)
    }

    var installedID: UInt64 { contents == nil ? compressedID : originalID }

    // macOS can rewrite both MAC labels on a whole-wrapper swap. Keep
    // labelled wrappers at their paths instead of interpreting private labels.
    static func preserveRoot(_ path: String) throws -> Bool {
        if getxattr(path, "com.apple.macl", nil, 0, 0, XATTR_NOFOLLOW) >= 0 { return true }
        guard errno == ENOATTR else { throw Problem("无法核实应用的访问标签：" + path) }
        return false
    }

    static var folder: URL { Receipt.folder.deletingLastPathComponent().appendingPathComponent("Exchanges") }

    static func interrupted() -> [Replacement] {
        let files = try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        return (files ?? []).compactMap { file in
            guard let data = try? Data(contentsOf: file),
                  let record = try? PropertyListDecoder().decode(Self.self, from: data),
                  FileManager.default.fileExists(atPath: record.backup) ||
                  (record.backup.hasPrefix("/private/var/tmp/.apfs-exchange-") &&
                   FileManager.default.fileExists(atPath: URL(fileURLWithPath: record.backup).deletingLastPathComponent().path))
                  else { return nil }
            return record
        }
    }

    static func trash(_ url: URL) throws -> URL? {
        var result: NSURL?
        try FileManager.default.trashItem(at: url, resultingItemURL: &result)
        return result as URL?
    }

    private func identity(_ path: String, _ inode: UInt64) -> Bool {
        var st = stat()
        return lstat(path, &st) == 0 && st.st_dev == device && st.st_ino == inode
            && (st.st_mode & S_IFMT) == S_IFDIR
    }

    private var from: String { contents == nil ? source : source + "/Contents" }
    private var to: String { contents == nil ? backup : backup + "/Contents" }

    private func identities(swapped: Bool) -> Bool {
        if let contents {
            return identity(source, originalID) && identity(backup, compressedID)
                && identity(from, swapped ? contents.compressed : contents.original)
                && identity(to, swapped ? contents.original : contents.compressed)
        }
        return identity(from, swapped ? compressedID : originalID) && identity(to, swapped ? originalID : compressedID)
    }

    func exchange(plan: Plan, signature: SignatureState = .valid, canDiscard: inout Bool, recycle: (URL) throws -> URL?) throws -> String? {
        let fm = FileManager.default
        let log = Self.folder.appendingPathComponent(UUID().uuidString + ".plist")
        try fm.createDirectory(at: Self.folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try PropertyListEncoder().encode(self).write(to: log, options: .atomic)
        var keepLog = false
        defer { if !keepLog { try? fm.removeItem(at: log) } }

        var errorReport = ACReport()
        guard ac_recheck(source, backup, plan.ptr, ACBefore, &errorReport) else { throw Problem(errorReport.errorText) }
        guard identities(swapped: false) else { throw Problem("交换前应用身份异常") }
        guard renamex_np(from, to, UInt32(RENAME_SWAP)) == 0 else {
            if errno == EPERM { throw AppManagementDenied() }
            throw Problem("替换失败，原件未动：\(String(cString: strerror(errno)))")
        }
        // From this instruction on the stage may hold the only original.
        canDiscard = false
        do {
            guard identities(swapped: true) else { throw Problem("交换后的应用身份异常") }
            let finishSignature = try Service.beginSignatureCheck(source)
            // A known bad signature cannot attest to all the files. Finish
            // diagnostics first in that case, then recheck both entire trees.
            // For a valid original the two independent checks still overlap.
            let checked = signature == .valid ? ac_recheck(source, backup, plan.ptr, ACExchanged, &errorReport) : nil
            try signature.requireMatch(finishSignature())
            guard checked ?? ac_recheck(source, backup, plan.ptr, ACExchanged, &errorReport) else {
                throw Problem(errorReport.errorText)
            }
            guard identities(swapped: true) else { throw Problem("复核期间应用身份发生变化") }
            return try recycle(URL(fileURLWithPath: backup))?.path
        } catch {
            guard identities(swapped: true),
                  renamex_np(from, to, UInt32(RENAME_SWAP)) == 0,
                  identities(swapped: false) else {
                keepLog = true
                throw RecoveryRequired("无法确认回退状态，已保留现场。请核对这两个位置：\n\(source)\n\(backup)\n" + error.localizedDescription)
            }
            // Only a verified, unchanged temporary copy may be discarded.
            canDiscard = ac_recheck(source, backup, plan.ptr, ACRestored, &errorReport)
            if !canDiscard {
                keepLog = true
                throw RecoveryRequired("原应用已恢复。请检查暂存目录：\(backup)\n" + error.localizedDescription)
            }
            throw Problem("原应用已恢复。" + error.localizedDescription)
        }
    }
}
