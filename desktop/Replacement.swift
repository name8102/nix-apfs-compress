import Foundation

// Journal entries are hints for the owner after interruption, never authority
// to rename or delete anything. Neither side is automatically "cleaned up".
struct Replacement: Codable {
    let source: String
    let backup: String
    let originalID: UInt64
    let compressedID: UInt64
    let device: Int32

    static var folder: URL { Receipt.folder.deletingLastPathComponent().appendingPathComponent("Exchanges") }

    static func interrupted() -> [Replacement] {
        let files = try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        return (files ?? []).compactMap { file in
            guard let data = try? Data(contentsOf: file),
                  let record = try? PropertyListDecoder().decode(Self.self, from: data),
                  FileManager.default.fileExists(atPath: record.backup) else { return nil }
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

    func exchange(plan: Plan, canDiscard: inout Bool, recycle: (URL) throws -> URL?) throws -> String? {
        let fm = FileManager.default
        let log = Self.folder.appendingPathComponent(UUID().uuidString + ".plist")
        try fm.createDirectory(at: Self.folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try PropertyListEncoder().encode(self).write(to: log, options: .atomic)
        var keepLog = false
        defer { if !keepLog { try? fm.removeItem(at: log) } }

        var errorReport = ACReport()
        guard ac_recheck(source, backup, plan.ptr, ACBefore, &errorReport) else { throw Problem(errorReport.errorText) }
        guard renamex_np(source, backup, UInt32(RENAME_SWAP)) == 0 else {
            throw Problem("无法交换应用，原安装未动：\(String(cString: strerror(errno)))。可改为导出副本。")
        }
        // From this instruction on the stage may hold the only original.
        canDiscard = false
        do {
            guard identity(source, compressedID), identity(backup, originalID) else { throw Problem("交换后的应用身份异常") }
            try Service.verify(source)
            guard ac_recheck(source, backup, plan.ptr, ACExchanged, &errorReport) else { throw Problem(errorReport.errorText) }
            return try recycle(URL(fileURLWithPath: backup))?.path
        } catch {
            guard identity(source, compressedID), identity(backup, originalID),
                  renamex_np(source, backup, UInt32(RENAME_SWAP)) == 0,
                  identity(source, originalID), identity(backup, compressedID) else {
                keepLog = true
                throw Problem("无法确认回退状态，已保留现场。请核对这两个位置：\n\(source)\n\(backup)\n" + error.localizedDescription)
            }
            // Only a verified, unchanged temporary copy may be discarded.
            canDiscard = ac_recheck(source, backup, plan.ptr, ACRestored, &errorReport)
            if !canDiscard { keepLog = true }
            throw Problem("原应用已恢复。" + (canDiscard ? "" : "请检查暂存目录：\(backup)\n") + error.localizedDescription)
        }
    }
}
