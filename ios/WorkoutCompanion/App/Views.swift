import SwiftUI

private let disclosure = "Your companion is an AI, not a person or a coach."

struct RootView: View {
    @EnvironmentObject var app: AppModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            if app.credentials == nil {
                EnrollView()
            } else if app.profile?.onboarding == "pending" {
                PreferencesView(isOnboarding: true)
            } else {
                HomeView()
            }
        }
        .task { await app.loadProfile() }
        .accessibilityHidden(app.call != nil)
        .overlay {
            if let call = app.call {
                CallView(model: call, end: app.endCall).transition(.opacity)
            }
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.25), value: app.call != nil)
        .preferredColorScheme(.dark)
    }
}

struct EnrollView: View {
    @EnvironmentObject var app: AppModel
    @State private var address = ""
    @State private var fingerprint = ""
    @State private var code = ""
    @State private var connecting = false

    var body: some View {
        NavigationStack {
            Form {
                Group {
                    Section("Your computer") {
                        TextField("Address", text: $address, prompt: Text(verbatim: "https://192.168.1.20:8765")).keyboardType(.URL)
                        TextField("Certificate SHA-256 fingerprint", text: $fingerprint, axis: .vertical)
                        Text("Read the fingerprint from the computer's screen (ywc certs). Do not copy it from a message.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    Section("One-time code") {
                        TextField("Code", text: $code)
                    }
                    Section {
                        Button(connecting ? "Connecting…" : "Connect this phone") {
                            connecting = true
                            Task {
                                await app.enroll(address: address, fingerprint: fingerprint, code: code)
                                connecting = false
                            }
                        }
                        .disabled(connecting || address.isEmpty || code.isEmpty)
                        if !app.message.isEmpty { Text(app.message).foregroundStyle(.orange) }
                    }
                    Section { Text(disclosure).font(.footnote) }
                }
                .listRowBackground(Theme.surface)
            }
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .obsidianList()
            .navigationTitle("Set up")
        }
    }
}

/// Onboarding and settings share one form. Both can be left without answering.
struct PreferencesView: View {
    let isOnboarding: Bool
    @EnvironmentObject var app: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var unit = ""
    @State private var voice = "Kore"
    @State private var remember = false

    var body: some View {
        if isOnboarding {
            NavigationStack { form }
        } else {
            form
        }
    }

    private var form: some View {
        Form {
            Group {
                TextField("What should I call you? (optional)", text: $name)
                Picker("Weight unit", selection: $unit) {
                    Text("Ask me").tag("")
                    Text("Pounds").tag("lb")
                    Text("Kilograms").tag("kg")
                }
                Picker("Voice (from the next call)", selection: $voice) {
                    ForEach(app.profile?.voiceChoices ?? [voice], id: \.self) { Text($0).tag($0) }
                }
                if isOnboarding {
                    Section {
                        Toggle("Personal memory (optional)", isOn: $remember).frame(minHeight: 44)
                    } footer: {
                        Text(MemoryModel.invitation).foregroundStyle(Theme.secondary)
                    }
                }
                Section {
                    Button(isOnboarding ? "Done" : "Save") { save(onboarding: isOnboarding ? "done" : nil) }
                    if isOnboarding { Button("Skip") { Task { await app.save(ProfileChange(onboarding: "skipped")) } } }
                    if !app.message.isEmpty { Text(app.message).foregroundStyle(.orange) }
                }
                if isOnboarding {
                    Section { Text("A voice call for your lifting: tell it your sets, or just talk.") }
                }
                Section { Text(disclosure).font(.footnote) }
            }
            .listRowBackground(Theme.surface)
        }
        .obsidianList()
        .navigationTitle(isOnboarding ? "Welcome" : "Profile")
        .onAppear {
            name = app.profile?.preferredName ?? ""
            unit = app.profile?.preferredUnit ?? ""
            voice = app.profile?.voice ?? "Kore"
        }
    }

    private func save(onboarding: String?) {
        Task {
            if isOnboarding, remember {
                await app.agreeToMemory()
                guard app.message.isEmpty else { return }
            }
            await app.save(ProfileChange(preferredName: name.isEmpty ? nil : name, voice: voice,
                                         onboarding: onboarding, preferredUnit: unit.isEmpty ? nil : unit, clearsUnit: unit.isEmpty))
            if !isOnboarding, app.message.isEmpty { dismiss() }
        }
    }
}

struct HomeView: View {
    @EnvironmentObject var app: AppModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showMenu = false
    @AccessibilityFocusState private var menuButtonFocused: Bool

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            if showMenu {
                MenuView {
                    showMenu = false
                    menuButtonFocused = true
                }
                .transition(.opacity)
            } else {
                home.transition(.opacity)
            }
        }
        .foregroundStyle(Theme.text)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.2), value: showMenu)
    }

    private var home: some View {
        VStack(spacing: 12) {
            HStack {
                Text("Your Workout Companion").font(.footnote).tracking(1).foregroundStyle(Theme.secondary)
                Spacer()
                Button { showMenu = true } label: {
                    Label("Menu", systemImage: "line.3.horizontal").font(.footnote).frame(minWidth: 44, minHeight: 44)
                }
                .accessibilityFocused($menuButtonFocused)
            }
            ScrollView {
                VStack(spacing: 16) {
                    Text("Ready when you are.").font(.largeTitle.weight(.light)).multilineTextAlignment(.center)
                        .padding(.top, 24)
                    Button { app.startCall() } label: {
                        ZStack {
                            OrbView(diameter: 200)
                            Image(systemName: "phone.fill").font(.system(size: 30)).foregroundStyle(Theme.silver)
                        }
                        .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("Start a call")
                    .accessibilityAddTraits(.isButton)
                    .disabled(app.call != nil)
                    Text("Tap to connect").font(.title3)
                    Text("Your AI workout companion").font(.subheadline).foregroundStyle(Theme.secondary)
                    if !app.message.isEmpty {
                        VStack(spacing: 8) {
                            Text(app.message).foregroundStyle(Theme.warning).multilineTextAlignment(.center)
                            Button("Try again") { Task { await app.loadProfile() } }.frame(minHeight: 44)
                        }
                        .card()
                    }
                }
                .frame(maxWidth: .infinity)
            }
            Text(disclosure).font(.footnote).foregroundStyle(Theme.secondary).multilineTextAlignment(.center)
        }
        .padding(.horizontal, Theme.inset)
        .padding(.bottom, 8)
        .tint(Theme.silver)
    }
}

/// Replaces home while open: no orb and no call action.
struct MenuView: View {
    let close: () -> Void
    @EnvironmentObject var app: AppModel
    @AccessibilityFocusState private var closeFocused: Bool

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Button(action: close) { Label("Home", systemImage: "house") }
                    NavigationLink { HistoryView() } label: { Label("History and records", systemImage: "clock") }
                    if let memory = app.memory {
                        NavigationLink { MemoryView(api: memory) } label: { Label("Memory", systemImage: "brain") }
                    }
                    NavigationLink { PreferencesView(isOnboarding: false) } label: { Label("Profile", systemImage: "person") }
                    NavigationLink { SettingsView() } label: { Label("Settings", systemImage: "gearshape") }
                }
                .listRowBackground(Theme.surface)
            }
            .environment(\.defaultMinListRowHeight, 60)
            .obsidianList()
            .navigationTitle("Menu")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button(action: close) { Label("Close menu", systemImage: "xmark").frame(minWidth: 44, minHeight: 44) }
                        .accessibilityFocused($closeFocused)
                }
            }
        }
        .tint(Theme.silver)
        .onAppear { closeFocused = true }
    }
}

struct SettingsView: View {
    @EnvironmentObject var app: AppModel
    @State private var confirmForget = false

    var body: some View {
        Form {
            Group {
                Section("Connection") {
                    LabeledContent("Server", value: app.credentials?.server.url.absoluteString ?? "Not set up")
                    if !app.message.isEmpty { Text(app.message).foregroundStyle(Theme.warning) }
                }
                Section("Privacy") {
                    Text("Speech is recognized on this phone. In this version it is sent only to a test server with a mock voice; a live voice service receives no real speech.")
                    Text(disclosure)
                }
                Section {
                    Button("Forget this server", role: .destructive) { confirmForget = true }
                }
            }
            .listRowBackground(Theme.surface)
        }
        .obsidianList()
        .navigationTitle("Settings")
        .confirmationDialog("Forget this server? You will need a new code to connect again.",
                            isPresented: $confirmForget, titleVisibility: .visible) {
            Button("Forget", role: .destructive) { app.forgetServer() }
        }
    }
}

struct HistoryView: View {
    @EnvironmentObject var app: AppModel
    @State private var days: [Day] = []
    @State private var records: [LoggedSet] = []
    @State private var loaded = false

    var body: some View {
        List {
            if !loaded {
                ProgressView("Loading")
            } else if !app.message.isEmpty {
                Text(app.message).foregroundStyle(Theme.warning)
                Button("Try again") { Task { await load() } }
            } else if days.isEmpty {
                Text("No sets recorded yet.")
            }
            if !records.isEmpty {
                Section("Heaviest weights") { ForEach(records) { row($0) } }
            }
            ForEach(days) { day in
                Section(String(day.session.startedAt.prefix(10))) { ForEach(day.sets) { row($0) } }
            }
        }
        .obsidianList()
        .navigationTitle("History")
        .task { await load() }
    }

    private func row(_ item: LoggedSet) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(item.exercise.capitalized).font(.subheadline).foregroundStyle(Theme.secondary)
            Text("\(item.loadText) × \(item.repsText)").monospacedDigit()
        }
        .accessibilityElement(children: .combine)
        .listRowBackground(Theme.surface)
    }

    private func load() async {
        loaded = false
        records = await app.records()
        days = await app.history()
        loaded = true
    }
}
