import AppKit
import SwiftUI

@MainActor
func checkWorkspaceLayout() throws {
    _ = NSApplication.shared
    let model = Browser()
    model.cataloguing = false
    model.targets = (0..<3).map { i in
        Target(path: "/tmp/Fixture \(i).app", name: "Application with a long name \(i)", section: .apps)
    }
    model.selection = [model.targets[0].id]
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1230, height: 750),
                          styleMask: [.titled, .resizable], backing: .buffered, defer: false)
    let host = NSHostingView(rootView: WorkspaceView(model: model))
    host.sizingOptions = [] // Exercise the proposed width, not the view's preferred size.
    window.contentView = host

    func descendants(_ view: NSView) -> [NSView] {
        [view] + view.subviews.flatMap(descendants)
    }

    // Resize the same window: a wide inspector used to survive shrinking the window.
    for width in [1230, 1050, 800, 600, 1230] {
        if width == 600 { model.selection = Set(model.targets.map(\.id)) }
        let selected = model.selection
        window.setContentSize(NSSize(width: width, height: 540))
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.1))
        host.layoutSubtreeIfNeeded()
        let views = descendants(host)
        let splits = views.compactMap { $0 as? NSSplitView }
        let table = views.compactMap { $0 as? NSTableView }.first { $0.tableColumns.count > 1 }
        guard let table, !splits.isEmpty else { throw Problem("No application list at \(width) pt") }
        for view in splits.flatMap(\.arrangedSubviews) + [table] {
            let rect = view.convert(view.bounds, to: host)
            try expect(rect.minX >= -1 && rect.maxX <= CGFloat(width) + 1, "Clipped at \(width) pt: \(rect)")
        }
        try expect(model.selection == selected, "Lost selection resizing to \(width) pt")
    }
}
