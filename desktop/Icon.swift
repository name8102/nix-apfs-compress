import AppKit

let out = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let px = size * scale
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
            samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        let ctx = NSGraphicsContext.current!.cgContext
        ctx.scaleBy(x: CGFloat(px) / 1024, y: CGFloat(px) / 1024)
        let background = NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 188, yRadius: 188)
        ctx.setShadow(offset: CGSize(width: 0, height: -12), blur: 30, color: NSColor.black.withAlphaComponent(0.3).cgColor)
        let indigo = NSColor(srgbRed: 0.09, green: 0.20, blue: 0.58, alpha: 1)
        indigo.setFill()
        background.fill()
        ctx.setShadow(offset: .zero, blur: 0, color: nil)
        NSGradient(starting: indigo, ending: NSColor(srgbRed: 0.05, green: 0.72, blue: 0.83, alpha: 1))!
            .draw(in: background, angle: 65)
        for (offset, alpha) in [(444, 0.58), (530, 1.0)] {
            NSColor.white.withAlphaComponent(alpha).setFill()
            NSBezierPath(roundedRect: NSRect(x: 252, y: offset, width: 520, height: 54), xRadius: 26, yRadius: 26).fill()
        }
        for flip in [-1, 1] {
            let arrow = NSBezierPath()
            arrow.move(to: NSPoint(x: 388, y: 512 + 225 * flip))
            arrow.line(to: NSPoint(x: 512, y: 512 + 139 * flip))
            arrow.line(to: NSPoint(x: 636, y: 512 + 225 * flip))
            arrow.lineWidth = 55
            arrow.lineJoinStyle = .round
            arrow.lineCapStyle = .round
            NSColor.white.setStroke()
            arrow.stroke()
        }
        NSGraphicsContext.restoreGraphicsState()
        let name = "icon_\(size)x\(size)" + (scale == 2 ? "@2x" : "") + ".png"
        try bitmap.representation(using: .png, properties: [:])!.write(to: out.appendingPathComponent(name))
    }
}
