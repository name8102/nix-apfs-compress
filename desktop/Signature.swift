import Foundation
import Security

// Receipts describe the source. The evidence used for an exchange is
// collected afresh, never restored from an old receipt.
enum SourceSignature: String, Codable {
    case valid, sideband, unsigned, unsignedComponent, resources, legacy, invalid

    var label: String {
        switch self {
        case .valid: "原签名有效"
        case .sideband: "原签名有效 · 附加属性异常"
        case .unsigned: "原应用未签名"
        case .unsignedComponent: "原应用含未签名组件"
        case .resources: "原签名资源不一致"
        case .legacy: "原签名规则过旧"
        case .invalid: "原签名无效"
        }
    }
}

struct SignatureState: Equatable {
    let status: SourceSignature
    private let code: OSStatus
    private let details: [String]
    private let sideband: Bool

    static let valid = SignatureState(status: .valid, code: 0, details: [], sideband: false)

    // Parallel codesign can report a different first failing framework each
    // time. On failure only, get structured, serial diagnostics from Security.
    // Compare component and resource paths relative to the bundle, not the
    // location of the private staging directory or localized error strings.
    static func diagnose(_ path: String) throws -> SignatureState {
        let root = URL(fileURLWithPath: path, isDirectory: true)
        let unknown = Problem("无法确认原件或副本的签名状态。")
        func inspect(_ sideband: Bool) throws -> (OSStatus, [String: Any]) {
            // Never reuse a static code object after a failed validation.
            var code: SecStaticCode?
            guard SecStaticCodeCreateWithPath(root as CFURL, [], &code) == errSecSuccess, let code else { throw unknown }
            let flags = kSecCSCheckAllArchitectures | kSecCSCheckNestedCode | kSecCSStrictValidate
                | kSecCSRestrictSymlinks | kSecCSSingleThreaded | (sideband ? kSecCSRestrictSidebandData : 0)
            var failure: Unmanaged<CFError>?
            let result = SecStaticCodeCheckValidityWithErrors(code, SecCSFlags(rawValue: flags), nil, &failure)
            let error = failure?.takeRetainedValue() as Error?
            if result == errSecSuccess { return (result, [:]) }
            guard let problem = error as NSError?, problem.domain == NSOSStatusErrorDomain,
                  problem.code == Int(result) else { throw unknown }
            return (result, problem.userInfo)
        }

        var (code, info) = try inspect(true)
        let sideband = code == errSecCSInvalidAssociatedFileData
        if sideband {
            // Finder information can mask a genuine signature failure.
            // The full tree comparison also covers the attributes themselves.
            (code, info) = try inspect(false)
        }
        let status: SourceSignature
        switch code {
        case errSecSuccess where sideband: status = .sideband
        case errSecCSUnsigned: status = info[kSecCFErrorPath as String] == nil ? .unsigned : .unsignedComponent
        case errSecCSUnsignedNestedCode: status = .unsignedComponent
        case errSecCSBadResource, errSecCSResourcesNotFound, errSecCSResourcesInvalid,
             errSecCSResourcesNotSealed, errSecCSResourceDirectoryFailed: status = .resources
        case errSecCSWeakResourceEnvelope, errSecCSWeakResourceRules: status = .legacy
        case errSecCSSignatureFailed, errSecCSInfoPlistFailed: status = .invalid
        default: throw unknown
        }
        var details = [String]()
        for key in [kSecCFErrorPath, kSecCFErrorResourceAdded, kSecCFErrorResourceAltered, kSecCFErrorResourceMissing] {
            guard let value = info[key as String] else { continue }
            for entry in value as? [Any] ?? [value] {
                guard let url = entry as? URL, url.isFileURL else { throw unknown }
                // standardizedFileURL also rewrites /private/tmp to /tmp.
                let file = url.absoluteURL.path
                guard file.hasPrefix(path + "/") else { throw unknown }
                details.append((key as String) + ":" + file.dropFirst(path.count))
            }
        }
        if let arch = info[kSecCFErrorArchitecture as String] as? String { details.append("arch:" + arch) }
        return SignatureState(status: status, code: code, details: details.sorted(), sideband: sideband)
    }

    func requireMatch(_ observed: SignatureState) throws {
        guard observed == self else { throw Problem("签名校验失败：与原应用的签名状态不一致。") }
    }
}
