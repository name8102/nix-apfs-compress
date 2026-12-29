import SwiftUI

func percentage(_ ratio: Double) -> String {
    if ratio == 0 { return "0%" }
    if ratio < 0.001 { return "<0.1%" }
    return ratio.formatted(.percent.precision(.fractionLength(1)))
}

private let savingsHelp = "按压缩文件还原后的分配块估算。节省比例 = 已节省 ÷（当前占用 + 已节省）。共享块、快照与废纸篓会影响实际释放量。"

struct Overview: View {
    let items: [Target]
    let compact: Bool
    var body: some View {
        let sum = Totals(items)
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: compact ? 9 : 18) {
                metric("已压缩 / 已统计", "\(sum.compressed) / \(sum.measured)")
                metric("当前占用", sum.measured > 0 ? bytes(sum.allocated) : "—")
                VStack(alignment: .leading, spacing: 3) {
                    Text(compact && sum.measured > 0 ? "已节省 · " + percentage(sum.fraction) : "已节省")
                        .foregroundStyle(.secondary).font(.caption)
                    HStack(alignment: .firstTextBaseline, spacing: 7) {
                        Text(sum.measured > 0 ? bytes(sum.saving) : "—").font(.title3.weight(.semibold))
                        if !compact && sum.measured > 0 {
                            Text(percentage(sum.fraction)).font(.callout.weight(.medium))
                        }
                    }.foregroundStyle(.teal)
                }.help(savingsHelp)
            }
            .lineLimit(1).minimumScaleFactor(0.8).monospacedDigit()
            if sum.overlapping > 0 || sum.incomplete > 0 {
                Text([sum.overlapping > 0 ? "已排除 \(sum.overlapping) 个重叠目录" : "",
                      sum.incomplete > 0 ? "\(sum.incomplete) 项统计不完整" : ""]
                    .filter { !$0.isEmpty }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
            }
        }.padding(.horizontal, 14).padding(.vertical, 11)
    }

    func metric(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).foregroundStyle(.secondary).font(.caption)
            Text(value).font(.title3.weight(.semibold))
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct Footprint: View {
    let totals: Totals
    var body: some View {
        let s = totals
        VStack(alignment: .leading, spacing: 9) {
            Text("已节省").foregroundStyle(.secondary)
            HStack(alignment: .firstTextBaseline) {
                Text(bytes(s.saving)).font(.system(size: 29, weight: .semibold, design: .rounded))
                Spacer()
                Text(percentage(s.fraction)).font(.title3.weight(.medium))
            }.foregroundStyle(s.saving > 0 ? Color.teal : .primary).monospacedDigit()
            ProgressView(value: s.fraction).tint(.teal)
            LabeledContent("当前占用", value: bytes(s.allocated))
            if s.saving > 0 {
                LabeledContent("未压缩时约", value: bytes(s.allocated + s.saving))
            }
            LabeledContent("已压缩文件", value: "\(s.compressedFiles.formatted()) / \(s.files.formatted())")
        }.help(savingsHelp)
    }
}

struct SelectionInspector: View {
    @ObservedObject var model: Browser
    let items: [Target]
    let stacked: Bool
    var body: some View {
        let totals = Totals(items)
        ScrollView {
            VStack(alignment: .leading, spacing: 15) {
                Label("已选 \(items.count) 项", systemImage: "checkmark.circle").font(.title3.bold())
                if stacked { actions }
                if totals.measured > 0 { Footprint(totals: totals) }
                if totals.measured != items.count {
                    Text("已统计 \(totals.measured) 项" + (totals.overlapping > 0 ? " · 排除重叠目录" : ""))
                        .font(.callout).foregroundStyle(.secondary)
                }
                if !stacked { actions }
                if items.contains(where: { !$0.app && $0.scan?.report.canWrite != false }) {
                    DirectoryPolicy(model: model, items: items)
                }
                Divider()
                ForEach(items) { item in
                    HStack {
                        Text(item.name).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        Text(item.scan == nil ? "未统计" : item.restriction != nil ? "仅分析" :
                                item.needsAdministrator ? "需授权" : bytes(item.scan!.report.saving))
                            .font(.callout).foregroundStyle(.secondary)
                    }.help(item.path)
                }
            }.padding(18).frame(maxWidth: .infinity, alignment: .leading)
        }.background(.background.secondary)
    }

    private var actions: some View {
        HStack {
            Button("批量压缩…") { model.request(items) }
                .buttonStyle(.borderedProminent)
            Button("刷新所选") { model.scan(items) }
        }.disabled(model.busy)
    }
}

struct DirectoryPolicy: View {
    @ObservedObject var model: Browser
    let items: [Target]
    var folders: [Target] { items.filter { !$0.app && $0.scan?.report.canWrite != false } }
    var body: some View {
        let days = Set(folders.map { $0.policy.days })
        let writable = Set(folders.map { $0.policy.writable })
        VStack(alignment: .leading, spacing: 9) {
            Picker("静置时间", selection: Binding(get: { days.count == 1 ? days.first! : -1 }, set: { d in
                guard d >= 0 else { return }
                for item in folders {
                    model.setPolicy(Policy(days: d, writable: item.policy.writable), path: item.path)
                }
            })) {
                if days.count > 1 { Text("各自设置").tag(-1) }
                Text("不限").tag(0)
                ForEach([7, 30, 90, 180], id: \.self) { Text("至少 \($0) 天").tag($0) }
            }
            Picker("文件范围", selection: Binding(get: { writable.count > 1 ? -1 : writable.contains(true) ? 1 : 0 }, set: { value in
                guard value >= 0 else { return }
                for item in folders {
                    model.setPolicy(Policy(days: item.policy.days, writable: value == 1), path: item.path)
                }
            })) {
                if writable.count > 1 { Text("各自设置").tag(-1) }
                Text("仅只读文件").tag(0)
                Text("包括可写文件").tag(1)
            }
            if writable.contains(true) { Text("可写文件仅限闲置、可再生的内容。").font(.caption).foregroundStyle(.secondary) }
        }.disabled(model.busy)
    }
}

struct Confirmation: View {
    @ObservedObject var model: Browser
    let batch: Batch
    var body: some View {
        let work = batch.ready
        let many = batch.selected.count > 1
        let apps = work.filter(\.app).count
        VStack(alignment: .leading, spacing: 15) {
            Label(many ? "压缩 \(work.count) 项" : "压缩 " + (work.first?.name ?? ""),
                  systemImage: "arrow.down.to.line").font(.title2.bold()).lineLimit(2)
            if many {
                if work.count < batch.selected.count {
                    Text("跳过 \(batch.selected.count - work.count) 项").foregroundStyle(.secondary)
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 9) {
                        ForEach(batch.selected) { item in
                            HStack {
                                VStack(alignment: .leading) {
                                    Text(item.name).fontWeight(.medium)
                                    Text(item.path).font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                                }
                                Spacer()
                                if let why = batch.skipReason(item) {
                                    Text("跳过 · " + why).font(.callout).foregroundStyle(.secondary).lineLimit(1).help(why)
                                } else {
                                    Text(action(item)).font(.callout)
                                }
                            }
                        }
                    }
                }.frame(height: min(245, CGFloat(batch.selected.count) * 45))
            } else if let item = work.first {
                Text(item.path).textSelection(.enabled)
                if !item.app { Text(action(item)).foregroundStyle(.secondary) }
            }
            if batch.admins > 0 {
                Label(many ? "\(batch.admins) 个应用，开始前一次授权" : "本次需管理员授权", systemImage: "touchid")
                    .foregroundStyle(.secondary)
            }
            if apps > 0 { Text("请退出应用和更新器。校验后原位替换，原件移入废纸篓。") }
            if apps < work.count { Text("请先停止写入并备份。目录逐文件替换，无法整体撤销。请勿用于数据库、同步目录或唯一副本。") }
            HStack {
                Spacer()
                Button("取消", role: .cancel) { model.pending = nil }.keyboardShortcut(.cancelAction)
                Button(batch.admins > 0 ? "授权并压缩" : many ? "开始压缩" : apps > 0 ? "压缩并替换" : "确认压缩") {
                    model.pending = nil
                    DispatchQueue.main.async { model.apply(batch) }
                }.buttonStyle(.borderedProminent).disabled(work.isEmpty)
            }
        }.padding(24).frame(width: many ? 545 : 460)
    }

    func action(_ item: Target) -> String {
        if item.app { return item.needsAdministrator ? "需授权" : "替换应用" }
        let age = item.policy.days == 0 ? "不限时间" : "静置 ≥ \(item.policy.days) 天"
        return age + (item.policy.writable ? " · 含可写" : " · 仅只读")
    }
}

struct BatchReport: View {
    @ObservedObject var model: Browser
    let result: Batch.Result
    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            Text("批量处理结果").font(.title2.bold())
            Text("完成 \(result.completed) · 跳过 \(result.skipped) · 异常 \(result.issues) · 节省 \(bytes(result.saving))")
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(result.entries) { entry in
                        VStack(alignment: .leading, spacing: 4) {
                            HStack {
                                Text(entry.item.name).fontWeight(.medium).help(entry.item.path)
                                Spacer()
                                if let record = entry.receipt { Text(bytes(record.saving)).foregroundStyle(.teal) }
                                if entry.reason != nil { Text(entry.skipped ? "跳过" : "请检查").foregroundStyle(.secondary) }
                            }
                            if let status = entry.receipt?.sourceSignature {
                                Text(status.label).font(.callout).foregroundStyle(.secondary)
                            }
                            if let reason = entry.reason {
                                Text(reason).font(.callout).textSelection(.enabled)
                                    .foregroundStyle(entry.skipped ? Color.secondary : .orange)
                            }
                        }
                    }
                }
            }.frame(maxHeight: 320)
            if result.entries.contains(where: { $0.receipt != nil && $0.item.app }) {
                Text("原件已移入废纸篓，清理前仍占空间。").foregroundStyle(.secondary)
            }
            HStack {
                Spacer()
                Button("完成") { model.showResult = false }.keyboardShortcut(.defaultAction)
            }
        }.padding(24).frame(width: 545)
    }
}
