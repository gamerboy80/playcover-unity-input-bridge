import SwiftUI
import UniformTypeIdentifiers

@main
struct PatchManagerApp: App {
    @NSApplicationDelegateAdaptor(Manager.self) var manager

    var body: some Scene {
        Window("Patch Manager", id: "manager") {
            LibraryView(manager: manager)
                .frame(minWidth: 790, minHeight: 530)
                .onAppear { manager.refresh() }
        }
        .defaultSize(width: 930, height: 640)
    }
}

struct GameIcon: View {
    let game: Game
    let size: CGFloat
    var body: some View {
        let icon = NSImage(contentsOf: game.url.appendingPathComponent("AppIcon60x60@2x.png"))
            ?? NSWorkspace.shared.icon(forFile: game.path)
        Image(nsImage: icon).resizable().frame(width: size, height: size)
            .clipShape(RoundedRectangle(cornerRadius: size * 0.22))
            .accessibilityHidden(true)
    }
}

struct LibraryView: View {
    @ObservedObject var manager: Manager

    func addGame() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.applicationBundle]
        panel.prompt = "Add Game"
        if panel.runModal() == .OK, let url = panel.url {
            manager.refresh(select: url.resolvingSymlinksInPath().path)
        }
    }

    var body: some View {
        NavigationSplitView {
            List(selection: $manager.selection) {
                Section("Installed games") {
                    ForEach(manager.games) { game in
                        HStack(spacing: 11) {
                            GameIcon(game: game, size: 38)
                            VStack(alignment: .leading, spacing: 4) {
                                Text(game.name).fontWeight(.medium).lineLimit(1)
                                HStack(spacing: 5) {
                                    Circle().fill(game.badge.color).frame(width: 7, height: 7)
                                    Text(game.badge.title).font(.callout).foregroundStyle(.secondary)
                                }
                            }
                        }.padding(.vertical, 5).tag(game.id).help(game.path)
                    }
                }
            }
            .navigationSplitViewColumnWidth(min: 215, ideal: 240, max: 320)
            .safeAreaInset(edge: .bottom) {
                Button(action: addGame) { Label("Add Game…", systemImage: "plus") }
                    .buttonStyle(.plain).keyboardShortcut("o")
                    .frame(maxWidth: .infinity, alignment: .leading).padding()
                    .disabled(manager.busy != nil)
            }
        } detail: {
            VStack(spacing: 0) {
                if let game = manager.games.first(where: { $0.id == manager.selection }) {
                    Details(game: game, manager: manager).id(game.id)
                } else if manager.busy != nil {
                    ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ContentUnavailableView {
                        Label("No game selected", systemImage: "gamecontroller")
                    } description: {
                        Text("Select a game or add a supported .app from another folder.")
                    } actions: {
                        Button("Add Game…", action: addGame)
                    }
                }
                Divider()
                HStack(spacing: 8) {
                    if let busy = manager.busy {
                        ProgressView().controlSize(.small)
                        Text(busy)
                    } else if let result = manager.result {
                        Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                        Text(result)
                    } else {
                        Text(manager.games.count == 1 ? "1 game · Local profiles" : "\(manager.games.count) games · Local profiles")
                    }
                    Spacer()
                    Button { manager.showLog = true } label: {
                        Label("Activity", systemImage: "terminal")
                    }.buttonStyle(.plain).disabled(manager.log.isEmpty)
                }
                .font(.callout).foregroundStyle(.secondary).padding(.horizontal, 20).frame(height: 42)
            }
            .toolbar {
                Button { manager.refresh() } label: { Label("Refresh", systemImage: "arrow.clockwise") }
                    .keyboardShortcut("r").help("Refresh game and patch status")
                    .disabled(manager.busy != nil)
            }
        }
        .alert("Patch Manager", isPresented: Binding(get: { manager.failure != nil },
                                                    set: { if !$0 { manager.failure = nil } })) {
            Button("Show Activity") { manager.showLog = true }
            Button("OK", role: .cancel) {}
        } message: { Text(manager.failure ?? "") }
        .sheet(isPresented: $manager.showLog) {
            VStack(alignment: .leading, spacing: 14) {
                Text("Activity").font(.title2.bold())
                ScrollView {
                    Text(manager.log).font(.system(.callout, design: .monospaced))
                        .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                }
                HStack {
                    Button("Copy Log") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(manager.log, forType: .string)
                    }
                    Spacer()
                    Button("Done") { manager.showLog = false }.keyboardShortcut(.defaultAction)
                }
            }.padding(22).frame(width: 610, height: 420)
        }
    }
}

// Use the property wrapper with Command Line Tools SDKs that lack SwiftUIMacros.
private typealias ViewState<Value> = SwiftUI.State<Value>

struct Details: View {
    let game: Game
    @ObservedObject var manager: Manager
    @ViewState private var selected = ""
    @ViewState private var pending: Action?

    var profile: Profile? {
        game.profiles.first { $0.id == selected } ?? game.profiles.first { !$0.test || game.status != "unpatched" }
    }

    @ViewBuilder var actions: some View {
        switch game.status {
        case "installed":
            Button("Uninstall…", role: .destructive) { pending = .restore }
            Button("Update Patch…") { pending = .update }
                .buttonStyle(.borderedProminent).disabled(game.plugin || game.error != nil)
        case "unpatched" where !game.plugin:
            Button("Install Patch…") { pending = .install }
                .buttonStyle(.borderedProminent).disabled(profile == nil)
        case "changed", "prepared", "restoring":
            Button("Recover Original Files…") { pending = .restore }
        case "unsupported" where game.canResolve == true:
            Button("Detect Profile…") { pending = .resolve }.buttonStyle(.borderedProminent)
        default: EmptyView()
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack(spacing: 18) {
                    GameIcon(game: game, size: 76).shadow(color: .black.opacity(0.12), radius: 4, y: 2)
                    VStack(alignment: .leading, spacing: 5) {
                        Text(game.name).font(.title.bold())
                        if !game.version.isEmpty { Text("Version \(game.version)").foregroundStyle(.secondary) }
                    }
                    Spacer()
                    Button {
                        NSWorkspace.shared.activateFileViewerSelecting([game.url])
                    } label: { Label("Show in Finder", systemImage: "folder").labelStyle(.iconOnly) }
                        .help(game.path)
                }
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Label(game.badge.title, systemImage: game.badge.icon)
                                .font(.headline).foregroundStyle(game.badge.color)
                            Spacer()
                            actions
                        }
                        Text(game.message).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }.padding(12)
                }
                if !game.profiles.isEmpty {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("Patch details").font(.headline)
                        GroupBox {
                            VStack(spacing: 12) {
                                HStack {
                                    Label("Profile", systemImage: "slider.horizontal.3")
                                    Spacer()
                                    if game.status == "unpatched" && !game.plugin {
                                        Picker("Profile", selection: Binding(get: { profile?.id ?? "" }, set: { selected = $0 })) {
                                            if !game.profiles.contains(where: { !$0.test }) {
                                                Text("Choose a profile…").tag("")
                                            }
                                            ForEach(game.profiles) { Text($0.label).tag($0.id) }
                                        }.labelsHidden().fixedSize()
                                    } else { Text(profile?.label ?? "Test only") }
                                }
                                if let profile {
                                    Divider()
                                    HStack {
                                        Label("Profile ID", systemImage: "number")
                                        Spacer()
                                        Text(profile.id).font(.system(.callout, design: .monospaced)).textSelection(.enabled)
                                    }
                                    Divider()
                                    HStack {
                                        Label("Original files", systemImage: "externaldrive")
                                        Spacer()
                                        if let backup = profile.backup {
                                            Button("Show in Finder") { NSWorkspace.shared.open(URL(fileURLWithPath: backup)) }
                                                .buttonStyle(.link).help(backup)
                                        } else { Text("No backup") }
                                    }
                                }
                            }.padding(12)
                        }
                    }
                    if let profile {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Verification notes").font(.headline)
                            Label(profile.keyboard, systemImage: "keyboard")
                            Label(profile.trackpad, systemImage: "rectangle.and.hand.point.up.left")
                        }.foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }.padding(28).frame(maxWidth: 780)
        }
        .disabled(manager.busy != nil)
        .alert(item: $pending) { action in
            let warning = profile?.test == true && action != .restore ? "\n\nExperimental test profile. Gameplay may be affected." : ""
            let message = "Quit the game first. \(action.explanation)\(warning)\n\n\(game.path)"
            let confirm = { manager.perform(action, game: game, profile: profile) }
            return Alert(title: Text("\(action.title) for \(game.name)?"), message: Text(message),
                         primaryButton: action == .restore ? .destructive(Text(action.title), action: confirm)
                             : .default(Text(action.title), action: confirm),
                         secondaryButton: .cancel())
        }
    }
}
