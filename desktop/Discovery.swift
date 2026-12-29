import Foundation

enum SectionID: String, CaseIterable, Identifiable {
    case apps = "应用程序", tools = "开发工具", folders = "自选目录", history = "压缩记录"
    var id: Self { self }
    var icon: String {
        switch self {
        case .apps: "square.grid.2x2"
        case .tools: "hammer"
        case .folders: "folder"
        case .history: "clock.arrow.circlepath"
        }
    }
}

struct Target: Identifiable {
    let path: String
    let name: String
    let section: SectionID
    var version = ""
    var cask: String?
    var replacementRestriction: String?
    var needsAdministrator = false
    var id: String { path }
    var app: Bool { path.lowercased().hasSuffix(".app") }
    var scan: Scan?
    var failure: String?
    var activity: ACActivity?
    var usage: Service.Usage?
    var snapshots: Int?
    var installations: String?
    var policy = Policy()

    static func make(_ path: String, _ section: SectionID, name: String? = nil) -> Target {
        let url = URL(fileURLWithPath: path)
        var item = Target(path: path, name: name ?? url.lastPathComponent, section: section)
        if item.app {
            var root = stat()
            if lstat(path, &root) == 0 {
                item.replacementRestriction = Service.replacementRestriction(url, owner: root.st_uid)
                item.needsAdministrator = root.st_uid == 0 && item.replacementRestriction == nil
            }
            let file = url.appendingPathComponent("Contents/Info.plist")
            var infoStat = stat()
            if lstat(file.path, &infoStat) == 0, infoStat.st_mode & S_IFMT == S_IFREG,
               infoStat.st_flags & UInt32(SF_DATALESS) == 0, infoStat.st_size <= 4 * 1024 * 1024,
               let data = try? Data(contentsOf: file),
               let info = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any] {
                item.version = info["CFBundleShortVersionString"] as? String ?? ""
            }
        }
        item.policy.writable = section == .tools
        return item
    }
}

enum Discovery {
    static func children(_ url: URL) -> [URL] {
        (try? FileManager.default.contentsOfDirectory(at: url, includingPropertiesForKeys: [.isDirectoryKey],
                                                     options: [.skipsHiddenFiles])) ?? []
    }
    static func directory(_ path: String) -> Bool {
        var s = stat()
        return lstat(path, &s) == 0 && s.st_mode & S_IFMT == S_IFDIR && s.st_flags & UInt32(SF_DATALESS) == 0
    }
    static func targets() -> [Target] {
        let home = FileManager.default.homeDirectoryForCurrentUser
        var casks = [String: String]()
        var tools = [(String, String)]()
        for prefix in ["/opt/homebrew", "/usr/local"] {
            let root = URL(fileURLWithPath: prefix)
            for cask in children(root.appendingPathComponent("Caskroom")) {
                for version in children(cask) {
                    for link in children(version) where link.pathExtension.lowercased() == "app" {
                        if (try? link.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == true {
                            casks[link.resolvingSymlinksInPath().path] = version.lastPathComponent
                        }
                    }
                }
            }
            tools.append(("Homebrew · Cellar", prefix + "/Cellar"))
        }
        var items: [Target] = []
        for root in [URL(fileURLWithPath: "/Applications"), home.appendingPathComponent("Applications")] {
            for url in children(root) where url.pathExtension.lowercased() == "app" && directory(url.path) {
                guard url.path != Bundle.main.bundlePath else { continue }
                let launcher = url.appendingPathComponent("Contents/MacOS/run.sh")
                if let attr = try? launcher.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey]),
                   attr.isRegularFile == true, (attr.fileSize ?? .max) < 4096,
                   (try? String(contentsOf: launcher, encoding: .utf8))?.contains("steam://") == true { continue }
                var item = Target.make(url.path, .apps)
                item.cask = casks[item.path]
                items.append(item)
            }
        }
        tools.append(("Nix Store", "/nix/store"))
        for (name, relative) in [("Rust 工具链", ".rustup/toolchains"), ("Cargo 源码", ".cargo/registry/src"),
                                 ("uv 归档", ".cache/uv/archive-v0"), ("uv · Python", ".local/share/uv/python"),
                                 ("Go 模块", "go/pkg/mod"), ("VS Code 扩展", ".vscode/extensions")] {
            tools.append((name, home.appendingPathComponent(relative).path))
        }
        for (name, path) in tools where directory(path) {
            items.append(Target.make(path, .tools, name: name))
        }
        return items
    }

    static func plist(_ tool: String, _ args: [String]) -> [String: Any]? {
        guard let data = try? Service.output(tool, args) else { return nil }
        return try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
    }

    static func snapshots(_ mount: String) -> Int? {
        let dict = plist("/usr/sbin/diskutil", ["apfs", "listSnapshots", mount, "-plist"])
        return (dict?["Snapshots"] as? [Any])?.count
    }

    static func installations(_ app: String) -> String? {
        for path in [app + "/Contents/Info.plist", app] {
            guard let items = plist("/usr/sbin/pkgutil", ["--file-info-plist", path])?["path-info"] as? [[String: Any]]
                else { continue }
            let ids = Set(items.compactMap { $0["pkgid"] as? String })
            guard !ids.isEmpty,
                  let data = try? Data(contentsOf: URL(fileURLWithPath: "/Library/Receipts/InstallHistory.plist")),
                  let all = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [[String: Any]]
                else { continue }
            let hit = all.filter { !ids.isDisjoint(with: $0["packageIdentifiers"] as? [String] ?? []) }
            let versions = Set(hit.compactMap { $0["displayVersion"] as? String }.filter { !$0.isEmpty })
            if let last = hit.compactMap({ $0["date"] as? Date }).max() {
                return "\(hit.count) 条记录 · \(versions.count) 个已知版本 · 最近 \(last.formatted(date: .numeric, time: .omitted))"
            }
        }
        return nil
    }
}
