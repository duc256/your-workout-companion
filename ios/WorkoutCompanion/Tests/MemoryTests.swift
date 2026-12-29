import XCTest
@testable import WorkoutCompanion

private func sample(_ id: Int = 1, category: String = "person", text: String? = "Alex is your coworker.", sensitive: Bool = false, revision: Int = 1) -> MemoryItem {
    MemoryItem(memoryID: id, category: category, sensitive: sensitive, revision: revision, text: text, editText: text, createdAt: "2026-12-28", updatedAt: "2026-12-28")
}

private final class FakeMemory: MemoryService {
    var on = false
    var followups = false
    var items = [sample(1), sample(2, category: "preference", text: "You like science fiction.")]
    var failure: APIError?
    private(set) var log: [String] = []

    private func step(_ name: String) throws {
        log.append(name)
        if let failure {
            self.failure = nil
            throw failure
        }
    }
    func memoryPage() async throws -> MemoryPage {
        try step("page")
        return MemoryPage(settings: MemorySettings(on: on, followups: followups, count: items.count), consentVersion: 1, items: items)
    }
    func setMemory(on: Bool?, followups: Bool?) async throws -> MemorySettings {
        try step("set")
        if let on {
            self.on = on
            self.followups = false
        }
        if let followups { self.followups = followups }
        return MemorySettings(on: self.on, followups: self.followups, count: items.count)
    }
    func editMemory(_ item: MemoryItem, text: String) async throws -> MemoryItem {
        try step("edit \(item.memoryID) \(text)")
        return item
    }
    func deleteMemory(_ item: MemoryItem) async throws {
        try step("delete \(item.memoryID)")
        items.removeAll { $0.memoryID == item.memoryID }
    }
    func requestDeleteAll() async throws -> String {
        try step("request")
        return "ticket"
    }
    func deleteAll(confirmID: String) async throws {
        try step("delete all \(confirmID)")
        items = []
    }
}

@MainActor
final class MemoryPageTests: XCTestCase {
    func testTheExplanationFitsWhereItIsShown() {
        XCTAssertFalse(MemoryModel.whileOn.contains("If you turn"))
        XCTAssertTrue(MemoryModel.whileOff.contains("Memory is off"))
        XCTAssertFalse(MemoryModel.invitation.contains("everything here"))
    }

    func testTurningOffKeepsEverythingAndThenAsks() async {
        let server = FakeMemory()
        let model = MemoryModel(api: server)
        await model.load()
        XCTAssertEqual(model.page?.settings.on, false)
        await model.setOn(true)
        await model.setFollowups(true)
        XCTAssertEqual(model.page?.settings, MemorySettings(on: true, followups: true, count: 2))
        XCTAssertFalse(model.askAboutOld)
        await model.setOn(false)
        XCTAssertEqual(model.page?.settings, MemorySettings(on: false, followups: false, count: 2))
        XCTAssertTrue(model.askAboutOld)
        XCTAssertEqual(server.items.count, 2, "nothing is deleted without the button")
        await model.deleteAllConfirmed()
        XCTAssertTrue(server.log.contains("delete all ticket"))
        XCTAssertEqual(model.page?.items, [])
    }

    func testSearchFilterEditAndDelete() async {
        let server = FakeMemory()
        let model = MemoryModel(api: server)
        await model.load()
        model.search = "SCIENCE"
        XCTAssertEqual(model.visible.map(\.memoryID), [2])
        model.search = ""
        model.category = "person"
        XCTAssertEqual(model.visible.map(\.memoryID), [1])
        let saved = await model.edit(server.items[0], text: "Alex is your boss.")
        XCTAssertTrue(saved)
        XCTAssertTrue(server.log.contains("edit 1 Alex is your boss."))
        await model.delete(server.items[0])
        XCTAssertEqual(model.page?.items.map(\.memoryID), [2])
    }

    func testAnErrorIsShownAndTheListIsReadAgain() async {
        let server = FakeMemory()
        let model = MemoryModel(api: server)
        await model.load()
        server.failure = .server(409)
        let saved = await model.edit(server.items[0], text: "Alex is your boss.")
        XCTAssertFalse(saved)
        XCTAssertFalse(model.message.isEmpty)
        XCTAssertEqual(server.log.last, "page")
        server.failure = .unreachable
        await model.load()
        XCTAssertEqual(model.message, AppModel.explain(APIError.unreachable))
        XCTAssertNotNil(model.page, "the last known list stays")
    }
}

@MainActor
final class MemoryCallTests: XCTestCase {
    private var time = 0.0
    private let server = FakeMemory()

    private func makeModel() -> CallModel {
        CallModel(session: CallSession(makeTransport: { FakeTransport() }, sleep: { _ in }), speech: FakeSpeech(), audio: FakeAudio(), notifier: FakeNotifier(),
                  memory: server, defaults: UserDefaults(suiteName: UUID().uuidString)!, clock: { self.time })
    }

    private func saved(_ item: MemoryItem, action: String = "saved") -> ServerEvent {
        .memoryUpdated(MemoryUpdate(utteranceID: "a", action: action, items: [item]))
    }

    func testTheCardIsShortLivedAndLivesNextToTheWorkoutCards() {
        let model = makeModel()
        model.handle(.timerStarted(TimerStarted(timerID: 1, seconds: 90)))
        model.handle(saved(sample()))
        model.tick()
        XCTAssertNotNil(model.restRemaining)
        XCTAssertEqual(model.memoryCard, MemoryCard(items: [sample()], updated: false))
        XCTAssertNil(model.savedCard)
        time = 4
        model.handle(saved(sample(text: "Alex is your boss.", revision: 2), action: "updated"))
        time = 6
        model.tick()
        XCTAssertEqual(model.memoryCard?.updated, true)
        time = 9.5
        model.tick()
        XCTAssertNil(model.memoryCard)
    }

    func testRemovingOrSwitchingOffClearsWhatIsOnScreen() {
        let model = makeModel()
        model.handle(saved(sample()))
        model.handle(.memoryRemoved([9]))
        XCTAssertNotNil(model.memoryCard)
        model.handle(.screen(ScreenText(utteranceID: "b", text: "Alex is your coworker.", status: "memory")))
        model.handle(.memoryRemoved([1]))
        XCTAssertNil(model.memoryCard)
        XCTAssertEqual(model.screenText, "")
        model.handle(saved(sample()))
        model.handle(.memoryState(MemoryState(on: false, followups: false, count: 1, paused: false)))
        XCTAssertNil(model.memoryCard)
    }

    func testOnlyTheButtonDeletesAndAnOldDialogDisappears() async {
        let model = makeModel()
        let asked = MemoryConfirm(utteranceID: "a", action: "delete_all", confirmID: "t1", count: 2)
        model.handle(.memoryConfirm(asked))
        XCTAssertEqual(model.memoryConfirm, asked)
        XCTAssertEqual(server.log, [])
        time = 56
        model.tick()
        XCTAssertNil(model.memoryConfirm)
        model.handle(.memoryConfirm(asked))
        await model.deleteAllMemories(asked)
        XCTAssertEqual(server.log, ["delete all t1"])
        XCTAssertNil(model.memoryConfirm)
        server.failure = .server(409)
        await model.deleteAllMemories(asked)
        XCTAssertFalse(model.notice.isEmpty)
    }

    func testAPrivateMemoryArrivesWithoutItsText() throws {
        let text = "{\"type\":\"memory.updated\",\"seq\":3,\"utterance_id\":\"a\",\"action\":\"saved\",\"items\":[{\"memory_id\":4,\"category\":\"note\",\"sensitive\":true,"
            + "\"revision\":1,\"text\":null,\"edit_text\":null,\"created_at\":\"x\",\"updated_at\":\"x\"}]}"
        guard case .memoryUpdated(let update) = try ServerMessage.decode(text).event else { return XCTFail("not a memory") }
        XCTAssertNil(update.items.first?.text)
        XCTAssertEqual(update.items.first?.sensitive, true)
    }
}
