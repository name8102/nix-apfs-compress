import Foundation

func expect(_ predicate: @autoclosure () throws -> Bool, _ reason: String) throws {
    if try !predicate() { throw Problem(reason) }
}

@main
struct Smoke {
    static func launchFixture(_ path: String, bytes: Int) throws {
        let result = try Service.output(path + "/Contents/MacOS/Fixture",
                                        [path + "/Contents/Resources/resource.dat"])
        try expect(result == Data("\(bytes)\n".utf8), "launched app could not read its resource")
    }

    static func checkMappings(_ app: URL, _ resource: URL) throws {
        let file = try FileHandle(forUpdating: resource)
        defer { try? file.close() }
        var st = stat()
        try expect(fstat(file.fileDescriptor, &st) == 0, "stat mapped resource")
        func passive() -> Bool {
            ac_passive(getpid(), app.path, resource.path, UInt32(bitPattern: st.st_dev), st.st_ino, true, false)
        }
        let device = UInt32(bitPattern: st.st_dev)
        try expect(!ac_passive(getpid(), app.path, resource.path, device, st.st_ino, false, false), "unknown access")
        try expect(!ac_passive(getpid(), app.path, resource.path, device, st.st_ino + 1, false, true), "changed inode")
        try expect(!ac_passive(getpid(), app.path, resource.path, device, st.st_ino, true, true), "missing region")
        let length = Int(getpagesize())
        let read = mmap(nil, length, PROT_READ, MAP_PRIVATE, file.fileDescriptor, 0)
        try expect(read != MAP_FAILED, "map read-only")
        defer { munmap(read, length) }
        try expect(passive(), "external private read mapping")
        let write = mmap(nil, length, PROT_READ | PROT_WRITE, MAP_SHARED, file.fileDescriptor, 0)
        try expect(write != MAP_FAILED, "map writable")
        defer { munmap(write, length) }
        try expect(!passive(), "one writable mapping among multiple mappings")
    }

    static func checkParallelCopy(_ source: URL, _ work: URL, _ scan: Scan) throws {
        let fm = FileManager.default
        let out = work.appendingPathComponent("cancelled")
        try fm.createDirectory(at: out, withIntermediateDirectories: false)
        let caller = pthread_self()
        var previous: Int64 = -1
        do {
            _ = try Service.apply(source.path, scan: scan, destination: .export(out), progress: { count, _ in
                precondition(pthread_equal(caller, pthread_self()) != 0 && count >= previous)
                previous = count
                return count == 0
            })
            throw Problem("cancelled app copy published")
        } catch let p as Problem where p.message == "已停止" {}
        try expect(previous > 0 && (try fm.contentsOfDirectory(atPath: out.path)).isEmpty, "cancelled stage left behind")

        let candidate = work.appendingPathComponent("Parallel.app")
        var report = ACReport()
        var marks = Set<UInt64>()
        let plan = scan.plan!.ptr
        try expect(ac_apply(source.path, plan, candidate.path, true, &report, { _, _ in true },
                            { ino, _, _, _, _, saved in
            precondition(pthread_equal(caller, pthread_self()) != 0 && saved > 0)
            let inserted = marks.insert(ino).inserted
            precondition(inserted)
        }), report.errorText)
        let compressed = try Service.scan(candidate.path)
        try expect(marks.count >= 32 && compressed.report.compressed - scan.report.compressed == marks.count,
                   "lost copy markers")
        try expect(ac_compare(source.path, candidate.path, plan, false, &report), report.errorText)
        // Match size and mode but change one leaf after encoding. Installation
        // relies on the tree comparison, not a second pass in the encoder.
        let resource = candidate.appendingPathComponent("Contents/Resources/part-7")
        let handle = try FileHandle(forWritingTo: resource)
        try handle.write(contentsOf: Data([255]))
        try handle.close()
        try expect(!ac_compare(source.path, candidate.path, plan, false, &report)
                   && report.errorText.contains("内容不一致") && report.errorText.contains("part-7"), "changed leaf accepted")
        try expect(!ac_recheck(source.path, candidate.path, plan, ACBefore, &report), "reused failed comparison")
        print("Parallel app: progress, cancellation, markers and byte comparison verified")
    }

    // Enter at the transaction boundary with two equal trees carrying the
    // same broken signature. The file recheck alone would accept them.
    static func checkPublishedSignatureFailure(_ source: URL, _ candidate: URL) throws {
        let scan = try Service.scan(source.path, policy: Policy())
        let plan = scan.plan!
        var r = ACReport()
        try expect(ac_apply(source.path, plan.ptr, candidate.path, true, &r,
                            { _, _ in true }, { _, _, _, _, _, _ in }), "stage invalid fixture")
        try expect(ac_compare(source.path, candidate.path, plan.ptr, true, &r), r.errorText)
        let exchange = Replacement(source: source.path, backup: candidate.path,
                                   originalID: scan.report.rootID, report: r)
        var discard = false
        do {
            _ = try exchange.exchange(plan: plan, canDiscard: &discard) { _ in
                fatalError("recycled original despite failed signature")
            }
            throw Problem("published invalid signature")
        } catch let p as Problem where p.message.contains("原应用已恢复") && p.message.contains("签名校验失败") {}
        var info = stat()
        try expect(discard && lstat(source.path + "/Contents", &info) == 0 && info.st_ino == r.originalContents,
                   "signature failure did not restore original Contents")
        print("Published signature: rolled back despite matching bytes and metadata")
    }

    static func checkSourceSignatures(_ bundle: URL, _ work: URL) throws {
        let fm = FileManager.default
        let finder = work.appendingPathComponent("Finder.app")
        let plain = work.appendingPathComponent("Unsigned.app")
        for target in [finder, plain] { try fm.copyItem(at: bundle, to: target) }
        _ = try Service.output("/usr/bin/codesign", ["--remove-signature", plain.path])
        let info = finder.appendingPathComponent("Contents/Resources/part-1")
        let value = "00000000000000000000ffffffff000000000000000000000000000000000000"
        _ = try Service.output("/usr/bin/xattr", ["-wx", "com.apple.FinderInfo", value, info.path])
        let strict = try Service.beginSignatureCheck(bundle.path)()
        let attached = try Service.beginSignatureCheck(finder.path)()
        let unsigned = try Service.beginSignatureCheck(plain.path)()
        try expect(strict == .valid && attached.status == .sideband && unsigned.status == .unsigned, "source classification")
        do {
            try strict.requireMatch(attached)
            throw Problem("valid-to-sideband regression accepted")
        } catch let p as Problem where p.message.contains("签名校验失败") {}
        for (item, status) in [(finder, attached), (plain, unsigned)] {
            let backup = work.appendingPathComponent("Old-" + item.lastPathComponent)
            let result = try Service.compressApp(item.path, cached: nil, session: Admin.Session([], batch: true),
                                                recycle: { old in try fm.moveItem(at: old, to: backup); return backup })
            try expect(result.receipt.sourceSignature == status.status && result.receipt.saving > 0, "source status omitted")
            try Service.verify(item.path, matching: status)
            try Service.verify(backup.path, matching: status)
            let store = work.appendingPathComponent("SignatureReceipts")
            try result.receipt.save(in: store)
            try expect(Receipt.load(from: store).contains { $0.sourceSignature == status.status }, "lost source status")
        }
        let finderInfo = try Service.output("/usr/bin/xattr", ["-px", "com.apple.FinderInfo", info.path])
        try expect(String(decoding: finderInfo, as: UTF8.self).filter(\.isHexDigit).lowercased() == value, "removed FinderInfo")
        try Data("changed".utf8).write(to: finder.appendingPathComponent("Contents/Resources/part-3"))
        do {
            try Service.verify(finder.path, matching: attached)
            throw Problem("FinderInfo masked changed resource")
        } catch let p as Problem where p.message.contains("签名校验失败") {}
        print("Baseline: unsigned and FinderInfo retained, newly damaged signatures rejected")
    }

    static func checkContentsExchange(_ source: URL, _ candidate: URL) throws {
        let original = try Service.scan(source.path, policy: Policy())
        let plan = original.plan!
        var r = ACReport()
        try expect(ac_apply(source.path, plan.ptr, candidate.path, true, &r,
                            { _, _ in true }, { _, _, _, _, _, _ in }), "stage Contents")
        let extra = "Outside"
        for url in [source, candidate] { try Data().write(to: url.appendingPathComponent(extra)) }
        let withExtra = try Service.scan(source.path, policy: Policy())
        try expect(!ac_compare(source.path, candidate.path, withExtra.plan!.ptr, true, &r)
                   && r.errorText.contains("Contents 外"), "extra sibling accepted")
        for url in [source, candidate] { try FileManager.default.removeItem(at: url.appendingPathComponent(extra)) }
        func prepare() throws -> (Replacement, Plan) {
            let scan = try Service.scan(source.path, policy: Policy())
            try expect(ac_compare(source.path, candidate.path, scan.plan!.ptr, true, &r), r.errorText)
            return (Replacement(source: source.path, backup: candidate.path,
                                originalID: original.report.rootID, report: r), scan.plan!)
        }
        let (exchange, first) = try prepare()
        var discard = false
        do {
            _ = try exchange.exchange(plan: first, canDiscard: &discard) { _ in throw Problem("模拟回收失败") }
            throw Problem("missing rollback")
        } catch let p as Problem where p.message.contains("原应用已恢复") {}
        try expect(discard && exchange.installedID == original.report.rootID, "Contents rollback")
        let (retry, second) = try prepare()
        let trash = candidate.deletingLastPathComponent().appendingPathComponent("Original.app")
        _ = try retry.exchange(plan: second, canDiscard: &discard) { old in
            try FileManager.default.moveItem(at: old, to: trash)
            return trash
        }
        var info = stat()
        try expect(lstat(trash.path + "/Contents", &info) == 0 && info.st_ino == r.originalContents,
                   "wrong Contents in Trash")
        let receipt = Receipt(path: source.path, copy: false, device: r.device, root: retry.installedID,
                              contentsID: retry.contents?.compressed)
        try expect(try Service.scan(source.path, receipt: receipt).report.compressed > 0, "wrong Contents published")
        var outdated = receipt
        outdated.contentsID = r.originalContents
        do {
            _ = try Service.scan(source.path, receipt: outdated)
            throw Problem("wrong Contents receipt accepted")
        } catch let p as Problem where p.message.contains("应用内容目录已被替换") {}
        try Service.verify(trash.path)
        print("Labelled wrapper: Contents rollback, original and installed identities verified")
    }

    // Touch status times on both trees, then change labels and data without
    // changing file size or mtime. The result must not depend on codesign.
    static func checkExchangeGuards(_ source: URL, _ candidate: URL) throws {
        let plan = try Service.scan(source.path, policy: Policy()).plan!
        var report = ACReport()
        try expect(ac_apply(source.path, plan.ptr, candidate.path, true, &report,
                            { _, _ in true }, { _, _, _, _, _, _ in }), "stage guard fixture")
        try expect(ac_compare(source.path, candidate.path, plan.ptr, false, &report), report.errorText)
        func check(_ position: ACPosition) -> Bool {
            ac_recheck(source.path, candidate.path, plan.ptr, position, &report)
        }
        let suffix = "/Contents/Resources/resource.dat"
        let a = source.path + suffix, b = candidate.path + suffix
        func mark(_ path: String, _ add: Bool) throws {
            let args = add ? ["-w", "test.status", "1"] : ["-d", "test.status"]
            _ = try Service.output("/usr/bin/xattr", args + [path])
        }
        try expect(check(ACBefore), "pre-swap check")
        try mark(a, true)
        try mark(a, false)
        try expect(!check(ACBefore), "pre-swap status change accepted")
        try expect(renamex_np(source.path, candidate.path, UInt32(RENAME_SWAP)) == 0, "guard swap")
        try mark(a, true)
        try expect(!check(ACExchanged) && report.errorText.contains("扩展属性"), "label change accepted")
        try mark(a, false)
        try expect(check(ACExchanged), "ctime-only changes rejected: " + report.errorText)

        var st = stat()
        try expect(lstat(b, &st) == 0, "stat original")
        let handle = try FileHandle(forWritingTo: URL(fileURLWithPath: b))
        try handle.write(contentsOf: Data([66]))
        try expect(futimens(handle.fileDescriptor, [st.st_atimespec, st.st_mtimespec]) == 0, "restore mtime")
        try handle.close()
        try expect(!check(ACExchanged) && report.errorText.contains("文件内容"), "modified original accepted")
        try expect(renamex_np(source.path, candidate.path, UInt32(RENAME_SWAP)) == 0, "guard rollback")
        try expect(!check(ACRestored) && report.errorText.contains("文件内容"), "unsafe cleanup after rollback")
        print("Exchange guards: ctime-only drift, changed labels and restored-mtime writes distinguished")
    }

    @MainActor
    static func batch(_ work: URL) async throws {
        var items = [Target]()
        for i in 1...3 {
            let folder = work.appendingPathComponent("Batch \(i)")
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
            try Data(repeating: 70, count: 500_007 * i).write(to: folder.appendingPathComponent("file"))
            var item = Target.make(folder.path, .folders)
            item.policy = Policy(days: 0, writable: true)
            item.scan = try Service.scan(item.path)
            items.append(item)
        }
        // No receipt or UI state is needed to see compression on a later scan.
        let original = Totals(items)
        try expect(original.compressed == 0 && original.fraction == 0, "initial status")
        var existing = Target.make(work.appendingPathComponent("Install.app").path, .apps)
        existing.scan = try Service.scan(existing.path)
        try expect(CompressionFilter.compressed.matches(existing), "missing compressed fixture")
        try expect(Batch(selected: [existing]).ready.count == 1, "explicit retry disabled")
        var stale = existing
        stale.scan?.report.compressed = 0
        do {
            _ = try Service.compress(stale, session: Admin.Session([], batch: true))
            throw Problem("stale batch selection not skipped")
        } catch is AlreadyCompressed {}
        existing.needsAdministrator = true
        let mixed = Batch(selected: [existing, items[0]])
        try expect(mixed.admins == 0 && mixed.ready.count == 1 && mixed.requests.isEmpty, "skip before authorization")
        _ = try mixed.authorize() // no admin work: must not start a worker
        let skipped = await mixed.execute(stop: { false }) { item, offset in
            try expect(!item.app && offset == 0, "compressed app counted in queue")
            throw NoSavings()
        }
        try expect(skipped.skipped == 2 && skipped.entries[0].reason == "已压缩", "batch skip reason")
        let held = try FileHandle(forUpdating: URL(fileURLWithPath: items[1].path + "/file"))
        let queue = Batch(selected: items)
        let result = await queue.execute(stop: { false }) { item, _ in
            let outcome = try Service.compress(item)
            return (outcome.receipt, outcome.warning)
        }
        try held.close()
        try expect(result.completed == 2 && result.issues == 1 && result.saving > 0, "independent batch failures")
        for i in items.indices { items[i].scan = try Service.scan(items[i].path) }
        let current = Totals(items)
        try expect(current.compressed == 2 && current.compressedFiles == 2 && current.measured == 3, "compressed counts")
        try expect(current.saving == result.saving && current.saving + current.allocated == original.allocated,
                   "live block baseline")
        try expect(current.fraction == Double(result.saving) / Double(original.allocated), "weighted savings")
        try expect(items.filter(CompressionFilter.plain.matches).count == 1, "uncompressed filter")
        try expect(items.filter(CompressionFilter.compressed.matches).count == 2, "compressed filter")
        try expect(items[0].scan?.groups.first?.saving == items[0].scan?.report.saving, "live grouped bytes")
        var parent = Target.make(work.path, .folders)
        parent.scan = try Service.scan(work.path)
        let union = Totals(items + [parent])
        try expect(union.measured == 1 && union.overlapping == 3 && union.saving == parent.scan?.report.saving,
                   "overlapping roots counted once")
        let retry = await Batch(selected: items).execute(stop: { false }) { item, _ in
            let value = try Service.compress(item)
            return (value.receipt, value.warning)
        }
        try expect(retry.completed == 1 && retry.skipped == 2 && retry.issues == 0, "no repeated credit")
        var stop = false
        let halted = await queue.execute(stop: { stop }) { _, i in
            try expect(i == 0, "advanced after stopping")
            stop = true
            return (result.entries[0].receipt!, nil)
        }
        try expect(halted.completed == 1 && halted.skipped == 2, "stop between items")
        let denied = await queue.execute(stop: { false }) { _, _ in throw AuthorizationStopped(timeout: false) }
        try expect(denied.issues == 1 && denied.skipped == 2, "no retry after cancelled authorization")
        print("Batch: verified selection, savings, partial failure, retry, overlap and stop")
    }

    @MainActor
    static func main() async throws {
        setbuf(stdout, nil)
        try expect(CommandLine.arguments.count == 2, "expected test fixture executable")
        try expect(!Admin.trustedLocation("/tmp/apfs-compact-once"), "writable helper")
        var output = Admin.Output(receipt: Receipt(path: "/Applications/Fixture.app", copy: false))
        output.accept("S /private/var/tmp/.apfs-exchange-abcd1234 123 456")
        output.accept("M 5 8192 100 200 8 4096")
        output.accept("T /Users/test/.Trash/Fixture.app")
        try expect(!output.invalid && output.receipt.saving == 4096 && output.receipt.contentsID == 456, "admin receipt")
        output.accept("A")
        try expect(output.error is Replacement.AppManagementDenied, "App Management denial")
        output = Admin.Output(receipt: Receipt(path: "/Applications/Fixture.app", copy: false))
        output.accept("S /tmp/not-accepted 1 2")
        try expect(output.invalid, "untrusted staging location")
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
        let noise = work.appendingPathComponent("Noise")
        try fm.createDirectory(at: noise, withIntermediateDirectories: false)
        try Data(UInt8.min...UInt8.max).write(to: noise.appendingPathComponent("bytes"))
        let rejection = try Service.scan(noise.path, policy: policy)
        try expect(rejection.report.candidates == 1, "missing no-savings candidate")
        var prior = stat(), after = stat()
        try expect(lstat(noise.path, &prior) == 0, "noise directory")
        do {
            _ = try Service.apply(noise.path, scan: rejection)
            throw Problem("unexpected savings")
        } catch is NoSavings {}
        try expect(lstat(noise.path, &after) == 0 && prior.st_mtimespec.tv_sec == after.st_mtimespec.tv_sec
                   && prior.st_mtimespec.tv_nsec == after.st_mtimespec.tv_nsec, "staged rejected output")
        try expect(try Service.scan(tree.path, policy: Policy()).report.candidates == 0, "recent files")
        try expect(try Service.scan(tree.path, policy: Policy(days: 0)).report.candidates == 0, "writable files")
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
        } catch let p as Problem where p.message.contains("压缩清单") {}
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
        var earlier = receipts[0]
        let key = earlier.entries.keys.first!
        let more = Mark(inode: key.inode, size: key.size, seconds: key.seconds, nanos: key.nanos, blocks: key.blocks + 8)
        earlier.entries = [more: earlier.saving]
        try expect(try Service.scan(tree.path, receipt: earlier).remaining == earlier.saving, "block count decreased")
        try FileHandle(forUpdating: untouched).close()
        let changedState = try Service.scan(tree.path, receipt: receipts[0])
        try expect(changedState.remaining == 0 && changedState.report.saving == 0 && changedState.report.compressed == 0,
                   "writable open must clear live savings")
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
        try fm.copyItem(at: URL(fileURLWithPath: CommandLine.arguments[1]), to: macOS.appendingPathComponent("Fixture"))
        let plist = ["CFBundleIdentifier": "local.apfsfixture", "CFBundleExecutable": "Fixture",
                     "CFBundlePackageType": "APPL", "CFBundleVersion": "1"]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: bundle.appendingPathComponent("Contents/Info.plist"))
        try fm.createDirectory(at: bundle.appendingPathComponent("Contents/Resources"), withIntermediateDirectories: false)
        try data.write(to: bundle.appendingPathComponent("Contents/Resources/resource.dat"))
        for i in 0..<40 {
            let size = [511, 8192, 65536, 65537, 150001][i % 5]
            try Data(repeating: UInt8(i), count: size)
                .write(to: bundle.appendingPathComponent("Contents/Resources/part-\(i)"))
        }
        _ = try Service.output("/usr/bin/codesign", ["-fs", "-", bundle.path])
        try launchFixture(bundle.path, bytes: data.count)
        print("Original app: signed executable read its resource")
        try expect(try !Service.scan(macOS.path).report.canWrite, "bundle interior")
        let original = try Service.scan(bundle.path, policy: policy)
        try expect(Service.replacementRestriction(bundle, owner: 0)?.contains("root") == true, "root-owned preflight")
        do {
            try Service.preflightDeveloperID(bundle.path)
            throw Problem("ad hoc signature accepted for admin authorization")
        } catch let p as Problem where p.message.contains("Developer ID") {}
        try checkParallelCopy(bundle, work, original)
        let wrapped = work.appendingPathComponent("Wrapped.app")
        try fm.copyItem(at: bundle, to: wrapped)
        try checkContentsExchange(wrapped, work.appendingPathComponent("WrappedCopy.app"))
        let disposable = work.appendingPathComponent("Guard.app")
        try fm.copyItem(at: bundle, to: disposable)
        try checkExchangeGuards(disposable, work.appendingPathComponent("GuardCopy.app"))
        let out = work.appendingPathComponent("export")
        try fm.createDirectory(at: out, withIntermediateDirectories: false)
        let exported = try Service.apply(bundle.path, scan: original, destination: .export(out))
        let path = exported.receipt.path
        try Service.verify(path)
        try expect(try Service.scan(bundle.path).report.compressed == original.report.compressed, "source app changed")
        try expect(try Service.scan(path, receipt: exported.receipt).remaining == exported.receipt.saving, "export retention")
        try expect(try Data(contentsOf: URL(fileURLWithPath: path + "/Contents/Resources/resource.dat")) == data, "resource")
        try launchFixture(path, bytes: data.count)
        print("Export: executable read its compressed resource")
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
        try checkMappings(installed, resource)
        let reader = try FileHandle(forReadingFrom: resource)
        try Service.requireIdle(installed.path)
        try expect(try Service.usage(installed.path).blocking.isEmpty, "external read-only resource")
        try reader.close()
        let inUse = try FileHandle(forUpdating: resource)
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
        try launchFixture(installed.path, bytes: data.count)
        print("Application exchange: busy rejection, rollback, preservation and launch verified")
        try expect(replacement.receipt.sourceSignature == .valid, "valid original not recorded")
        try checkSourceSignatures(bundle, work)
        try different.write(to: bundle.appendingPathComponent("Contents/Resources/resource.dat"))
        let damaged = try Service.beginSignatureCheck(bundle.path)()
        try expect(damaged.status == .resources, "missing resource defect")
        try checkPublishedSignatureFailure(bundle, work.appendingPathComponent("InvalidCopy.app"))
        let invalid = work.appendingPathComponent("invalid")
        try fm.createDirectory(at: invalid, withIntermediateDirectories: false)
        let damagedPlan = try Service.scan(bundle.path, policy: policy)
        let copy = try Service.apply(bundle.path, scan: damagedPlan, destination: .export(invalid))
        try expect(copy.receipt.sourceSignature == .resources, "invalid export not flagged")
        try Service.verify(copy.receipt.path, matching: damaged)
        try Data("extra".utf8).write(to: invalid.appendingPathComponent(bundle.lastPathComponent + "/Contents/Resources/part-4"))
        do {
            try Service.verify(copy.receipt.path, matching: damaged)
            throw Problem("different resource damage accepted")
        } catch let p as Problem where p.message.contains("签名校验失败") {}
        let old = work.appendingPathComponent("DamagedOriginal.app")
        let preserved = try Service.compressApp(bundle.path, cached: nil, recycle: { url in
            try fm.moveItem(at: url, to: old)
            return old
        })
        try expect(preserved.receipt.sourceSignature == .resources, "invalid source not flagged")
        try Service.verify(bundle.path, matching: damaged)
        try Service.verify(old.path, matching: damaged)
        try expect(try !fm.contentsOfDirectory(atPath: work.path).contains { $0.hasPrefix(".apfs-exchange-") },
                   "replacement left staging")
        print("Signed app: verified \(exported.receipt.saving) bytes, copy launched")
        let history = ac_activity(tree.path) { true }
        try expect(!history.complete, "cancelled replay")
        try await batch(work)
        try checkWorkspaceLayout()
        print("OK")
    }
}
