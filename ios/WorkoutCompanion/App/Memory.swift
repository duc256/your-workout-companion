import Foundation
import SwiftUI

/// One personal memory as the server words it. The text is missing only on the call screen, for a private one.
struct MemoryItem: Codable, Equatable, Identifiable {
    let memoryID: Int
    let category: String
    let sensitive: Bool
    let revision: Int
    let text: String?
    let editText: String?
    let createdAt: String
    let updatedAt: String
    var id: Int { memoryID }

    enum CodingKeys: String, CodingKey {
        case memoryID = "memory_id", category, sensitive, revision, text
        case editText = "edit_text", createdAt = "created_at", updatedAt = "updated_at"
    }

    static let categories = ["event", "person", "preference", "goal", "feeling", "note"]

    static func title(_ category: String) -> String {
        switch category {
        case "event": return "Event"
        case "person": return "Person"
        case "preference": return "Like or dislike"
        case "goal": return "Goal"
        case "feeling": return "Feeling"
        default: return "Other"
        }
    }
}

struct MemorySettings: Codable, Equatable {
    let on: Bool
    let followups: Bool
    let count: Int
}

struct MemoryPage: Decodable, Equatable {
    let settings: MemorySettings
    let consentVersion: Int
    let items: [MemoryItem]
    enum CodingKeys: String, CodingKey { case settings, consentVersion = "consent_version", items }
}

// MARK: - Messages during a call

struct MemoryState: Decodable, Equatable {
    let on: Bool
    let followups: Bool
    let count: Int
    let paused: Bool
}

struct MemoryUpdate: Decodable, Equatable {
    let utteranceID: String
    let action: String
    let items: [MemoryItem]
    enum CodingKeys: String, CodingKey { case utteranceID = "utterance_id", action, items }
}

/// The server asks for a tap before anything is deleted. Speech can never answer it.
struct MemoryConfirm: Decodable, Equatable, Identifiable {
    let utteranceID: String
    let action: String
    let confirmID: String
    let count: Int
    var id: String { confirmID }
    enum CodingKeys: String, CodingKey { case utteranceID = "utterance_id", action, confirmID = "confirm_id", count }

    var question: String {
        action == "turn_off" ? "Memory is off. What should happen to your \(count) saved memories?" : "Delete all \(count) memories? Your workouts stay."
    }
}

struct MemoryCard: Equatable {
    let items: [MemoryItem]
    let updated: Bool
}

// MARK: - Memory page

@MainActor
final class MemoryModel: ObservableObject {
    /// Shown next to the switch. The server accepts "on" only together with this version.
    nonisolated static let consentVersion = 1
    private nonisolated static let terms = "events, people, likes, goals and feelings. They stay on your computer. "
        + "When one is needed for an answer, that one is given to the voice service. "
        + "Health, money, family and relationship problems are kept only if you clearly ask. "
    nonisolated static let whileOn = "Your companion keeps things you tell it: " + terms + "You can see, change or delete everything here."
    nonisolated static let whileOff = "Memory is off. If you turn it on, your companion keeps things you tell it: " + terms + "You can see, change or delete everything here."
    /// On the welcome screen, where nothing can be edited.
    nonisolated static let invitation = "If you turn this on, your companion keeps things you tell it: " + terms + "You can see, change or delete everything later: Menu, Memory."

    @Published private(set) var page: MemoryPage?
    @Published private(set) var message = ""
    @Published private(set) var busy = false
    @Published var askAboutOld = false
    @Published var search = ""
    @Published var category = ""

    private let api: MemoryService

    init(api: MemoryService) { self.api = api }

    var visible: [MemoryItem] {
        (page?.items ?? []).filter { item in
            (category.isEmpty || item.category == category) && (search.isEmpty || (item.text ?? "").localizedCaseInsensitiveContains(search))
        }
    }

    func load() async { await run { } }

    /// Turning off takes effect at once; only then comes the question about what is already kept.
    func setOn(_ on: Bool) async {
        await run { _ = try await self.api.setMemory(on: on, followups: nil) }
        if !on, message.isEmpty, let count = page?.settings.count, count > 0 { askAboutOld = true }
    }

    func setFollowups(_ on: Bool) async {
        await run { _ = try await self.api.setMemory(on: nil, followups: on) }
    }

    func edit(_ item: MemoryItem, text: String) async -> Bool {
        await run { _ = try await self.api.editMemory(item, text: text) }
        return message.isEmpty
    }

    func delete(_ item: MemoryItem) async {
        await run { try await self.api.deleteMemory(item) }
    }

    /// Called only by the button of the confirmation dialog.
    func deleteAllConfirmed() async {
        await run {
            let ticket = try await self.api.requestDeleteAll()
            try await self.api.deleteAll(confirmID: ticket)
        }
    }

    private func run(_ change: () async throws -> Void) async {
        busy = true
        defer { busy = false }
        var problem = ""
        do { try await change() } catch { problem = Self.explain(error) }
        do {
            page = try await api.memoryPage()
        } catch {
            if problem.isEmpty { problem = Self.explain(error) }
        }
        message = problem
    }

    static func explain(_ error: Error) -> String {
        switch error {
        case APIError.server(404): return "That memory is already gone."
        case APIError.server(409): return "It changed in the meantime. Please check and try again."
        case APIError.server(422): return "That could not be saved. Use 3 to 200 characters, and no passwords or account numbers."
        default: return AppModel.explain(error)
        }
    }
}

struct MemoryView: View {
    @StateObject private var model: MemoryModel
    @State private var confirmDeleteAll = false

    init(api: MemoryService) { _model = StateObject(wrappedValue: MemoryModel(api: api)) }

    var body: some View {
        List {
            if let page = model.page {
                switches(page.settings)
                if !model.message.isEmpty { problem }
                memories(page)
                if page.settings.count > 0 {
                    Section {
                        Button("Delete all memories", role: .destructive) { confirmDeleteAll = true }.frame(minHeight: 44)
                    }
                    .listRowBackground(Theme.surface)
                }
            } else if model.message.isEmpty {
                ProgressView("Loading").listRowBackground(Theme.surface)
            } else {
                problem
            }
        }
        .obsidianList()
        .navigationTitle("Memory")
        .searchable(text: $model.search, prompt: "Search memories")
        .disabled(model.busy && model.page != nil)
        .task { await model.load() }
        .confirmationDialog("Delete all \(model.page?.settings.count ?? 0) memories? Your workouts stay.", isPresented: $confirmDeleteAll, titleVisibility: .visible) {
            Button("Delete all", role: .destructive) { Task { await model.deleteAllConfirmed() } }
        }
        .confirmationDialog("Memory is off. What should happen to your saved memories?", isPresented: $model.askAboutOld, titleVisibility: .visible) {
            Button("Keep them, unused") {}
            Button("Delete all", role: .destructive) { Task { await model.deleteAllConfirmed() } }
        }
    }

    private var problem: some View {
        Section {
            Text(model.message).foregroundStyle(Theme.warning)
            Button("Try again") { Task { await model.load() } }.frame(minHeight: 44)
        }
        .listRowBackground(Theme.surface)
    }

    private func switches(_ settings: MemorySettings) -> some View {
        Section {
            Toggle("Personal memory", isOn: Binding(get: { settings.on }, set: { on in Task { await model.setOn(on) } }))
                .frame(minHeight: 44)
            Toggle("Natural follow-ups", isOn: Binding(get: { settings.followups }, set: { on in Task { await model.setFollowups(on) } }))
                .frame(minHeight: 44)
                .disabled(!settings.on)
                .accessibilityHint("Lets your companion ask once about an event you mentioned, such as how an interview went.")
        } footer: {
            Text(settings.on ? MemoryModel.whileOn : MemoryModel.whileOff).foregroundStyle(Theme.secondary)
        }
        .listRowBackground(Theme.surface)
    }

    @ViewBuilder
    private func memories(_ page: MemoryPage) -> some View {
        if page.items.isEmpty {
            Section { Text(page.settings.on ? "Nothing kept yet." : "Nothing is kept.").foregroundStyle(Theme.secondary) }
                .listRowBackground(Theme.surface)
        } else {
            Section {
                Picker("Show", selection: $model.category) {
                    Text("Everything").tag("")
                    ForEach(MemoryItem.categories, id: \.self) { Text(MemoryItem.title($0)).tag($0) }
                }
                if model.visible.isEmpty { Text("Nothing matches.").foregroundStyle(Theme.secondary) }
                ForEach(model.visible) { item in
                    NavigationLink { MemoryDetail(item: item, model: model) } label: { row(item) }
                }
            } header: {
                Text(page.settings.on ? "Kept" : "Kept, not used").foregroundStyle(Theme.secondary)
            }
            .listRowBackground(Theme.surface)
        }
    }

    private func row(_ item: MemoryItem) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Text(MemoryItem.title(item.category))
                if item.sensitive { Image(systemName: "lock.fill").accessibilityLabel("Private") }
            }
            .font(.footnote).foregroundStyle(Theme.secondary)
            Text(item.text ?? "")
        }
        .frame(minHeight: 44, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

struct MemoryDetail: View {
    let item: MemoryItem
    @ObservedObject var model: MemoryModel
    @Environment(\.dismiss) private var dismiss
    @State private var text = ""
    @State private var confirmDelete = false

    var body: some View {
        Form {
            Group {
                Section(MemoryItem.title(item.category)) {
                    TextField("Memory", text: $text, axis: .vertical).lineLimit(2...6)
                }
                Section {
                    Button("Save") { Task { if await model.edit(item, text: text) { dismiss() } } }
                        .disabled(model.busy || text.trimmingCharacters(in: .whitespaces).count < 3 || text == item.editText)
                    Button("Delete this memory", role: .destructive) { confirmDelete = true }.disabled(model.busy)
                    if !model.message.isEmpty { Text(model.message).foregroundStyle(Theme.warning) }
                }
                Section {
                    LabeledContent("Kept", value: String(item.createdAt.prefix(10)))
                    LabeledContent("Changed", value: String(item.updatedAt.prefix(10)))
                }
            }
            .listRowBackground(Theme.surface)
        }
        .obsidianList()
        .navigationTitle("Edit memory")
        .onAppear { if text.isEmpty { text = item.editText ?? item.text ?? "" } }
        .confirmationDialog("Delete this memory?", isPresented: $confirmDelete, titleVisibility: .visible) {
            Button("Delete", role: .destructive) {
                Task {
                    await model.delete(item)
                    dismiss()
                }
            }
        }
    }
}
