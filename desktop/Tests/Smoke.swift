import Foundation

func expect(_ predicate: @autoclosure () throws -> Bool, _ reason: String) throws {
    if try !predicate() { throw Problem(reason) }
}

@main
struct Smoke {
    static func main() throws {
        let fm = FileManager.default
        let work = try Service.canonical(fm.temporaryDirectory).appendingPathComponent(UUID().uuidString)
        let tree = work.appendingPathComponent("树")
        try fm.createDirectory(at: tree, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: work) }
        let data = Data(repeating: 65, count: 500_000)
        let untouched = tree.appendingPathComponent("留存")
        let changed = tree.appendingPathComponent("已变化")
        let linked = tree.appendingPathComponent("有硬链接")
        for path in [untouched, changed, linked] { try data.write(to: path) }
        try fm.linkItem(at: linked, to: work.appendingPathComponent("hardlink"))
        try fm.createSymbolicLink(at: tree.appendingPathComponent("链接"), withDestinationURL: work)
        let nested = tree.appendingPathComponent("DoNotTouch.app")
        try fm.createDirectory(at: nested, withIntermediateDirectories: false)
        try data.write(to: nested.appendingPathComponent("binary"))
        let policy = Policy(days: 0, writable: true)
        try expect(try Service.scan(tree.path, policy: Policy()).report.saving == 0, "recent files")
        try expect(try Service.scan(tree.path, policy: Policy(days: 0)).report.saving == 0, "writable files")
        do {
            _ = try Service.scan(tree.path, policy: policy) { _, _ in false }
            throw Problem("cancelled scan produced a plan")
        } catch let p as Problem where p.message == "已停止" {}
        let scan = try Service.scan(tree.path, policy: policy)
        try expect(scan.report.candidates == 2 && scan.report.shared == 1, "selection")
        try expect(try Service.scan(tree.path).report.compressed == 0, "preview modified data")
        try data.write(to: tree.appendingPathComponent("新文件"))
        let different = Data(repeating: 78, count: data.count)
        try different.write(to: changed)
        let held = try FileHandle(forReadingFrom: untouched)
        do {
            try Service.requireIdle(tree.path)
            throw Problem("open file not detected")
        } catch let p as Problem where p.message.contains("仍在使用") {}
        try expect(try Service.usage(tree.path).writable.isEmpty, "read-only open")
        do {
            try Service.requireIdle("/nonmatching-path", scan: scan)
            throw Problem("open inode not detected")
        } catch let p as Problem where p.message.contains("试压清单") {}
        try held.close()
        let writing = try FileHandle(forUpdating: changed)
        try expect(try Service.usage(tree.path).writable.contains(changed.path), "writable mode")
        try writing.close()
        let result = try Service.apply(tree.path, scan: scan)
        try expect(result.receipt.entries.count == 1, "changed or new file processed")
        try expect(try Data(contentsOf: changed) == different && Data(contentsOf: untouched) == data, "readback")
        try result.receipt.save(in: work)
        let receipts = Receipt.load(from: work)
        try expect(receipts.count == 1 && receipts[0].saving > 0, "saved receipt")
        let before = try Service.scan(tree.path, receipt: receipts[0])
        try expect(before.remaining == result.receipt.saving && before.report.compressed == 1, "retention")
        try FileHandle(forUpdating: untouched).close()
        try expect(try Service.scan(tree.path, receipt: receipts[0]).remaining == 0, "writable open")
        try expect(try Data(contentsOf: untouched) == data, "writable open content")
        let moved = work.appendingPathComponent("moved")
        try fm.moveItem(at: tree, to: moved)
        try fm.createDirectory(at: tree, withIntermediateDirectories: false)
        do {
            _ = try Service.apply(tree.path, scan: scan)
            throw Problem("replaced root accepted")
        } catch let p as Problem where p.message.contains("身份或权限") {}
        print("Folder: verified \(before.remaining) bytes, O_RDWR detected")
        let bundle = work.appendingPathComponent("Fixture.app")
        let macOS = bundle.appendingPathComponent("Contents/MacOS")
        try fm.createDirectory(at: macOS, withIntermediateDirectories: true)
        try fm.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: macOS.appendingPathComponent("Fixture"))
        let plist = ["CFBundleIdentifier": "local.apfsfixture", "CFBundleExecutable": "Fixture",
                     "CFBundlePackageType": "APPL", "CFBundleVersion": "1"]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: bundle.appendingPathComponent("Contents/Info.plist"))
        try fm.createDirectory(at: bundle.appendingPathComponent("Contents/Resources"), withIntermediateDirectories: false)
        try data.write(to: bundle.appendingPathComponent("Contents/Resources/resource.dat"))
        _ = try Service.output("/usr/bin/codesign", ["-fs", "-", bundle.path])
        try expect(try !Service.scan(macOS.path).report.canWrite, "bundle interior")
        let original = try Service.scan(bundle.path, policy: policy)
        let out = work.appendingPathComponent("export")
        try fm.createDirectory(at: out, withIntermediateDirectories: false)
        let exported = try Service.apply(bundle.path, scan: original, destination: .export(out))
        let path = exported.receipt.path
        try Service.verify(path)
        try expect(try Service.scan(bundle.path).report.compressed == original.report.compressed, "source app changed")
        try expect(try Service.scan(path, receipt: exported.receipt).remaining == exported.receipt.saving, "export retention")
        try expect(try Data(contentsOf: URL(fileURLWithPath: path + "/Contents/Resources/resource.dat")) == data, "resource")
        _ = try Service.output(path + "/Contents/MacOS/Fixture", [])
        do {
            _ = try Service.apply(bundle.path, scan: original, destination: .export(out))
            throw Problem("overwrote existing copy")
        } catch let p as Problem where p.message.contains("已有同名应用") {}
        let installed = work.appendingPathComponent("Install.app")
        try fm.copyItem(at: bundle, to: installed)
        let resource = installed.appendingPathComponent("Contents/Resources/resource.dat")
        let info = installed.appendingPathComponent("Contents/Info.plist")
        _ = try Service.output("/usr/bin/xattr", ["-w", "test.preserve", "fixture", info.path])
        _ = try Service.output("/bin/chmod", ["+a", NSUserName() + " allow read", info.path])
        let previous = try Service.scan(installed.path)
        let inUse = try FileHandle(forReadingFrom: resource)
        do {
            _ = try Service.compressApp(installed.path, cached: nil, recycle: { _ in fatalError() })
            throw Problem("replaced busy application")
        } catch let p as Problem where p.message.contains("仍在使用") {}
        try inUse.close()
        do {
            _ = try Service.compressApp(installed.path, cached: previous, recycle: { _ in throw Problem("模拟回收失败") })
            throw Problem("failed trash did not roll back")
        } catch let p as Problem where p.message.contains("原应用已恢复") {}
        try expect(try Service.scan(installed.path).report.rootID == previous.report.rootID, "rollback identity")
        let trash = work.appendingPathComponent("Recycled.app")
        let replacement = try Service.compressApp(installed.path, cached: previous, recycle: { old in
            try fm.moveItem(at: old, to: trash)
            return trash
        })
        try expect(try Service.scan(trash.path).report.rootID == previous.report.rootID, "wrong original")
        try expect(replacement.receipt.path == installed.path && replacement.receipt.originalInTrash == trash.path,
                   "replacement receipt")
        try expect(try Service.scan(installed.path, receipt: replacement.receipt).remaining == replacement.receipt.saving,
                   "replacement retention")
        try expect(try Data(contentsOf: resource) == data, "replacement changed content")
        try Service.verify(installed.path)
        try expect(try Service.output("/usr/bin/xattr", ["-p", "test.preserve", info.path]) == Data("fixture\n".utf8),
                   "extended attribute not preserved")
        _ = try Service.output(installed.appendingPathComponent("Contents/MacOS/Fixture").path, [])
        print("Application exchange: busy rejection, rollback, preservation and launch verified")
        try different.write(to: bundle.appendingPathComponent("Contents/Resources/resource.dat"))
        let invalid = work.appendingPathComponent("invalid")
        try fm.createDirectory(at: invalid, withIntermediateDirectories: false)
        do {
            _ = try Service.apply(bundle.path, scan: original, destination: .export(invalid))
            throw Problem("invalid app signature accepted")
        } catch let p as Problem where p.message.contains("签名校验失败") {}
        try expect(try fm.contentsOfDirectory(atPath: invalid.path).isEmpty, "invalid export left staging")
        print("Signed app: verified \(exported.receipt.saving) bytes, copy launched")
        let history = ac_activity(tree.path) { true }
        try expect(!history.complete, "cancelled replay")
        print("OK")
    }
}
