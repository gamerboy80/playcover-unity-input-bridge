import SwiftUI

struct Profile: Decodable, Identifiable {
    let id, keyboard, trackpad: String
    let backup: String?
    let test, detected: Bool

    var label: String {
        let source = detected ? "Detected" : "Reviewed"
        return test ? "\(source) · Test only" : source
    }
}

struct Game: Decodable, Identifiable {
    let path, name, version, status: String
    let profiles: [Profile]
    let plugin: Bool
    let update, error: String?
    let canResolve: Bool?
    var id: String { path }
    var url: URL { URL(fileURLWithPath: path) }

    var badge: (title: String, icon: String, color: Color) {
        if error != nil { return ("Needs attention", "exclamationmark.triangle.fill", .orange) }
        switch status {
        case "installed" where update == "changed" || update == "scripts":
            return ("Update available", "arrow.up.circle.fill", .blue)
        case "installed": return ("Installed", "checkmark.circle.fill", .green)
        case "unpatched" where plugin: return ("PlayCover plugin", "puzzlepiece.extension.fill", .purple)
        case "unpatched": return ("Not installed", "minus.circle", .secondary)
        case "unsupported": return ("No exact profile", "questionmark.circle", .orange)
        case "prepared", "restoring": return ("Recovery needed", "arrow.uturn.backward.circle.fill", .orange)
        default: return ("Needs attention", "exclamationmark.triangle.fill", .orange)
        }
    }

    var message: String {
        if let error { return error }
        if plugin {
            return "ZZZDesktopInput is in Custom Plugins. Remove it in PlayCover and refresh before installing or updating the bridge."
        }
        switch status {
        case "installed":
            switch update {
            case "scripts": return "Star Rail downloaded new menu scripts. Update to patch the active graphics panel."
            case "changed": return "Local patch files have changed. Update to rebuild the bridge for this game version."
            case "current": return "The installed patch matches this checkout. Uninstall before updating the game."
            default: return "This install predates revision tracking. Update once to enable local update checks."
            }
        case "unpatched": return "Install native keyboard, mouse and trackpad support. Disable PlayCover keymapping first."
        case "unsupported": return canResolve == true
            ? "Check this build for compatible input mappings without changing the game."
            : "This version has no matching profile. Check the available builds in the project guide."
        case "changed": return "Installed files have changed. Recovery will stop if any changes are unrecognized."
        default: return "A previous operation was interrupted. Restore the original files to finish recovery."
        }
    }
}

enum Action: String, Identifiable {
    case install, update, restore, resolve
    var id: String { rawValue }
    var title: String {
        switch self {
        case .install: return "Install Patch"
        case .update: return "Update Patch"
        case .restore: return "Uninstall Patch"
        case .resolve: return "Detect Profile"
        }
    }
    var explanation: String {
        switch self {
        case .install: return "The installer will back up the original files, install the input bridge and sign the game."
        case .update: return "The installer will rebuild and reapply the patch for this game version. Your original backup stays in place."
        case .restore: return "The installer will restore the original game files and remove the bridge. Your backup stays in place."
        case .resolve: return "This checks the game files and saves verified mappings locally. It leaves the game unchanged."
        }
    }
}

// Run the same checkout that owns the backups. Pass paths as arguments, never shell text.
private func run(_ script: String, _ arguments: [String]) async throws -> String {
    let root = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
    guard FileManager.default.fileExists(atPath: root.appendingPathComponent(script).path) else {
        throw ManagerError("Keep Patch Manager.app inside this project's build folder.")
    }
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    process.currentDirectoryURL = root
    process.arguments = ["-u", script] + arguments
    process.standardInput = FileHandle.nullDevice
    let pipe = Pipe()
    process.standardOutput = pipe
    process.standardError = pipe
    try process.run()
    let output = String(decoding: pipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
    process.waitUntilExit()
    guard process.terminationStatus == 0 else {
        throw ManagerError(output.isEmpty ? "The installer exited unexpectedly." : output)
    }
    return output
}

struct ManagerError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

@MainActor
final class Manager: NSObject, ObservableObject, NSApplicationDelegate {
    @Published var games = [Game]()
    @Published var selection: String?
    @Published var busy: String?
    @Published var log = ""
    @Published var showLog = false
    @Published var failure: String?
    @Published var result: String?
    private var extra = Set<String>()

    func applicationDidFinishLaunching(_ notification: Notification) {
        // The Dock can retain the generic icon from an earlier build at this path.
        if let url = Bundle.main.url(forResource: "PatchManager", withExtension: "icns"),
           let icon = NSImage(contentsOf: url) {
            NSApp.applicationIconImage = icon
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        busy == nil ? .terminateNow : .terminateCancel
    }

    func refresh(select path: String? = nil) {
        guard busy == nil else { return }
        if let path { extra.insert(path) }
        busy = "Checking game files…"
        result = nil
        Task { await scan(select: path ?? selection) }
    }

    private func scan(select path: String?) async {
        defer { busy = nil }
        do {
            let output = try await run("manager.py", Array(extra))
            games = try JSONDecoder().decode([Game].self, from: Data(output.utf8))
            selection = games.contains(where: { $0.id == path }) ? path : games.first?.id
        } catch {
            games = []
            failure = error.localizedDescription
            log += "\nScan failed\n\(error.localizedDescription)\n"
        }
    }

    func perform(_ action: Action, game: Game, profile: Profile?) {
        guard busy == nil else { return }
        busy = "\(action.title) · \(game.name)…"
        result = nil
        Task {
            log += "\n\(action.title) · \(game.name) \(game.version)\n"
            do {
                var args = [action.rawValue, "--app", game.path]
                if let profile { args += ["--profile", profile.id] }
                let output = try await run("patch.py", args)
                log += output
                result = output.contains("Profile switch cancelled") ? "Profile switch cancelled" : "\(action.title) completed"
            } catch {
                log += error.localizedDescription + "\n"
                failure = error.localizedDescription.split(separator: "\n").last.map(String.init) ?? "Operation failed."
            }
            await scan(select: game.path)
        }
    }
}
