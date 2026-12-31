import SwiftUI

struct CallView: View {
    @ObservedObject var model: CallModel
    let end: @MainActor () -> Void
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
#if DEBUG
    @State private var testLine = ""
    @State private var showTestInput = false
#endif

    var body: some View {
        VStack(spacing: 8) {
            header.dynamicTypeSize(...DynamicTypeSize.accessibility1)
            // At the largest text sizes the space goes to what has to be read.
            if !typeSize.isAccessibilitySize {
                OrbRegion(voice: model.voice, preparing: model.preparing, diameter: 180)
            }
            ScrollView { cards.padding(.vertical, 4) }
            controls
        }
        .padding(.horizontal, Theme.inset)
        .padding(.vertical, 12)
        .background(Theme.background.ignoresSafeArea())
        .foregroundStyle(Theme.text)
        .confirmationDialog(model.memoryConfirm?.question ?? "", isPresented: Binding(get: { model.memoryConfirm != nil }, set: { if !$0 { model.memoryConfirm = nil } }),
                            titleVisibility: .visible, presenting: model.memoryConfirm) { asked in
            if asked.action == "turn_off" { Button("Keep them, unused") { model.memoryConfirm = nil } }
            Button("Delete all", role: .destructive) { Task { await model.deleteAllMemories(asked) } }
        }
    }

    // MARK: - Header

    private var header: some View {
        VStack(spacing: 4) {
            Text("AI companion").font(.title.weight(.light))
            Text(statusText).font(.subheadline).foregroundStyle(Theme.secondary)
                .multilineTextAlignment(.center)
            if let startedAt = model.startedAt {
                Text(startedAt, style: .timer).font(.footnote.monospacedDigit())
                    .foregroundStyle(Theme.secondary).accessibilityLabel("Call time")
            }
            if model.isMock {
                Text(model.testSound ? "TEST SOUND: not the companion's voice" : "MOCK voice: no sound").font(.caption).foregroundStyle(Theme.warning)
                if let words = gymWordsText { Text(words).font(.caption).foregroundStyle(Theme.secondary) }
            }
        }
        .frame(maxWidth: .infinity)
#if DEBUG
        .overlay(alignment: .topTrailing) { testButton }
#endif
    }

    private var gymWordsText: String? {
        switch model.gymWords {
        case .none: return nil
        case .learning: return "Gym words: learning"
        case .ready: return "Gym words: on"
        case .failed: return "Gym words: off" + (model.gymWordsProblem.map { " (\($0))" } ?? "")
        }
    }

    var statusText: String {
        switch model.status {
        case .idle, .connecting: return "Calling…"
        case .ready:
            let states = [model.muted ? "You are muted" : nil, model.quiet ? "Staying quiet" : nil].compactMap { $0 }
            return states.isEmpty ? "Connected" : states.joined(separator: " · ")
        case .reconnecting: return "Reconnecting…"
        case .ended: return "Call ended"
        case .failed(.unauthorized): return "This phone is not enrolled"
        case .failed(.certificateRejected): return "Server certificate does not match"
        case .failed(.replacedByAnotherDevice): return "Another device took over this call"
        case .failed(.unsupportedServer): return "The server needs a different app version"
        case .failed(.protocolError): return "The server sent something unexpected"
        case .failed(.refused): return "The server refused this call"
        case .failed(.unreachable): return "Could not reach the server"
        }
    }

    // MARK: - Cards

    private var cards: some View {
        VStack(spacing: 12) {
            if let problem = model.listeningProblem { warning(problem, "mic.slash") }
            if !model.notice.isEmpty { warning(model.notice, "exclamationmark.triangle") }
            if !model.screenText.isEmpty { message }
            if typeSize.isAccessibilitySize, let remaining = model.restRemaining { rest(remaining) }
            if let card = model.savedCard { saved(card).transition(.opacity) }
            if !typeSize.isAccessibilitySize, let remaining = model.restRemaining { rest(remaining) }
            if let card = model.memoryCard { remembered(card).transition(.opacity) }  // below the workout cards
            if !model.mockCaption.isEmpty {
                Text("Mock voice: \(model.mockCaption)").font(.footnote).foregroundStyle(Theme.secondary)
            }
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.3), value: model.savedCard)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.3), value: model.memoryCard)
    }

    private func warning(_ text: String, _ icon: String) -> some View {
        Label(text, systemImage: icon).foregroundStyle(Theme.warning).card()
    }

    private var message: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 8) {
                if model.screenStatus == "withheld" {
                    Label("Not spoken", systemImage: "speaker.slash").foregroundStyle(Theme.warning)
                } else if model.screenRecognized {
                    Label("Set recognized", systemImage: "text.badge.checkmark").foregroundStyle(Theme.secondary)
                } else if model.screenStatus == "not_saved" {
                    Label("Not saved", systemImage: "xmark.circle").foregroundStyle(Theme.warning)
                }
                Text(model.screenText)
            }
            Spacer(minLength: 0)
            Button(action: model.dismissMessage) {
                Image(systemName: "xmark").frame(width: 44, height: 44)
            }
            .foregroundStyle(Theme.secondary)
            .accessibilityLabel("Dismiss message")
        }
        .card()
    }

    private func saved(_ card: SavedCard) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(card.corrected ? "Corrected" : "Saved", systemImage: "checkmark.circle.fill")
                .font(.footnote).foregroundStyle(Theme.saved)
            ForEach(card.sets) { item in
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.exercise.capitalized).font(.subheadline).foregroundStyle(Theme.secondary)
                    Text("\(item.loadText) × \(item.repsText)").font(.title2.weight(.semibold)).monospacedDigit()
                    if item.record.isRecord {
                        Label("Heaviest weight so far", systemImage: "trophy").font(.footnote).foregroundStyle(Theme.silver)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
        .card()
    }

    private func remembered(_ card: MemoryCard) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(card.updated ? "Memory updated" : "Memory saved", systemImage: "checkmark.circle.fill")
                .font(.footnote).foregroundStyle(Theme.saved)
            ForEach(card.items) { item in
                if let text = item.text { Text(text) }  // a private one is not shown here
            }
        }
        .accessibilityElement(children: .combine)
        .card()
    }

    private func rest(_ remaining: Int) -> some View {
        HStack {
            Label("Rest", systemImage: "timer").foregroundStyle(Theme.secondary)
            Spacer()
            Text("\(remaining / 60):\(String(format: "%02d", remaining % 60))")
                .font(.title.weight(.semibold)).monospacedDigit()
        }
        .accessibilityElement(children: .combine)
        .card()
    }

    // MARK: - Controls

    private var controls: some View {
        HStack(alignment: .top, spacing: 8) {
            control(model.muted ? "Unmute" : "Mute", model.muted ? "mic.slash.fill" : "mic.fill",
                    on: model.muted, action: model.toggleMute)
            control(model.quiet ? "Resume" : "Quiet", "moon.fill", on: model.quiet, action: model.toggleQuiet)
            control("Stop reply", "stop.fill", action: model.stopReply)
                .disabled(!model.canStopReply).opacity(model.canStopReply ? 1 : 0.4)
            control("End call", "phone.down.fill", fill: Theme.end, action: end)
        }
        // Like a tab bar: labels grow only so far, and a long press shows them large.
        .dynamicTypeSize(...DynamicTypeSize.xxLarge)
    }

    private func control(_ title: String, _ icon: String, on: Bool = false, fill: Color = Theme.raised,
                         action: @escaping @MainActor () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 22))
                    .frame(width: 64, height: 64)
                    .background(on ? Theme.silver : fill, in: Circle())
                    .overlay(Circle().stroke(Theme.border, lineWidth: 1))
                    .foregroundStyle(on ? Theme.background : Theme.text)
                Text(title).font(.caption).multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity)
        }
        .accessibilityShowsLargeContentViewer { Label(title, systemImage: icon) }
        .accessibilityLabel(title)
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    // MARK: - Test input (debug builds only)

#if DEBUG
    private var testButton: some View {
        Button { showTestInput = true } label: {
            Image(systemName: "keyboard").frame(width: 44, height: 44)
        }
        .foregroundStyle(Theme.steel)
        .accessibilityLabel("Test input, debug build")
        .sheet(isPresented: $showTestInput) {
            VStack(spacing: 16) {
                Text("Test line (debug build)").font(.headline)
                TextField("Say this to the server", text: $testLine).textFieldStyle(.roundedBorder)
                Button("Send") {
                    model.submitTestLine(testLine)
                    testLine = ""
                    showTestInput = false
                }
                .disabled(testLine.isEmpty)
            }
            .padding(Theme.inset)
            .presentationDetents([.height(220)])
        }
    }
#endif
}

private struct OrbRegion: View {
    @ObservedObject var voice: VoiceLevel
    let preparing: Bool
    let diameter: CGFloat

    var body: some View {
        OrbView(level: voice.level, preparing: preparing, diameter: diameter)
            .accessibilityElement()
            .accessibilityLabel(voice.level > 0 ? "Companion is speaking" : "Companion")
            .accessibilityHidden(voice.level == 0)
    }
}
