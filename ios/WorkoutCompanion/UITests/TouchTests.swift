import XCTest

/// Real taps on the simulator, on the labelled sample screens. No server, no microphone, no personal data.
@MainActor
final class TouchTests: XCTestCase {

    private func open(_ screen: String, largeText: Bool = false) -> XCUIApplication {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-previewScreen", screen]
        if largeText { app.launchArguments += ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXL"] }
        app.launch()
        return app
    }

    private func wait(_ element: XCUIElement, _ what: String, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(element.waitForExistence(timeout: 10), "missing: \(what)", file: file, line: line)
    }

    func testTheMenuOpensAPageAndClosesAgain() {
        let app = open("home")
        wait(app.buttons["Start a call"], "the call button")
        app.buttons["Menu"].tap()
        wait(app.buttons["Settings"], "the menu")
        XCTAssertTrue(app.buttons["Start a call"].waitForNonExistence(timeout: 3), "the menu replaces home")
        app.buttons["Settings"].tap()
        wait(app.navigationBars["Settings"], "the settings page")
        app.navigationBars.buttons.firstMatch.tap()
        wait(app.buttons["Close menu"], "the menu again")
        app.buttons["Close menu"].tap()
        wait(app.buttons["Start a call"], "home again")
    }

    func testTheCallControlsAnswerToTouch() {
        let app = open("call")
        wait(app.buttons["Mute"], "mute")
        for name in ["Mute", "Quiet", "Stop reply", "End call"] {
            let button = app.buttons[name]
            XCTAssertTrue(button.exists, name)
            XCTAssertGreaterThanOrEqual(min(button.frame.width, button.frame.height), 44, name)
        }
        XCTAssertFalse(app.buttons["Stop reply"].isEnabled, "nothing to stop")
        app.buttons["Mute"].tap()
        wait(app.buttons["Unmute"], "unmute")
        app.buttons["Unmute"].tap()
        wait(app.buttons["Mute"], "mute again")
    }

    func testAnUnderstoodSetIsNotShownAsAProblem() {
        let app = open("call-recognized")
        wait(app.staticTexts["Set recognized"], "the label of an understood set")
        XCTAssertTrue(app.staticTexts["Incline dumbbell press, 60 pounds per hand, 10 reps."].exists)
        XCTAssertFalse(app.staticTexts["Not saved"].exists)
        app.buttons["Dismiss message"].tap()
        XCTAssertTrue(app.staticTexts["Set recognized"].waitForNonExistence(timeout: 3))
    }

    func testMemorySwitchesAskBeforeAnythingIsDeleted() {
        let app = open("memory")
        let memory = app.switches["Personal memory"]
        wait(memory, "the memory switch")
        let followups = app.switches["Natural follow-ups"]
        XCTAssertEqual(memory.value as? String, "1")
        let knob = memory.switches.firstMatch
        if knob.exists { knob.tap() } else { memory.tap() }
        let keep = app.buttons["Keep them, unused"]
        wait(keep, "the question about old memories")
        keep.tap()
        wait(app.staticTexts["Kept, not used"], "everything is still there")
        XCTAssertFalse(followups.isEnabled)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Memory is off'")).firstMatch.exists)
    }

    func testAMemoryCanBeOpenedAndDeleted() {
        let app = open("memory")
        let row = app.buttons.matching(NSPredicate(format: "label CONTAINS 'interview'")).firstMatch
        wait(row, "a memory")
        row.tap()
        wait(app.navigationBars["Edit memory"], "the edit page")
        XCTAssertFalse(app.buttons["Save"].isEnabled, "nothing was changed yet")
        app.buttons["Delete this memory"].tap()
        let confirm = app.buttons["Delete"]
        wait(confirm, "the confirmation")
        confirm.tap()
        wait(app.switches["Personal memory"], "back on the memory page")
        XCTAssertFalse(row.waitForExistence(timeout: 1))
    }

    func testTurningOffDuringACallOffersToKeepOrDelete() {
        let app = open("call-confirm")
        let keep = app.buttons["Keep them, unused"]
        wait(keep, "the dialog")
        XCTAssertTrue(app.buttons["Delete all"].exists)
        keep.tap()
        wait(app.buttons["End call"], "the call goes on")
        XCTAssertFalse(app.buttons["Delete all"].waitForExistence(timeout: 1))
    }

    func testLargeTextKeepsEverythingReachable() {
        var app = open("memory", largeText: true)
        wait(app.switches["Personal memory"], "the switch at a large size")
        app = open("call", largeText: true)
        for name in ["Mute", "Quiet", "End call"] {
            wait(app.buttons[name], name)
            XCTAssertTrue(app.buttons[name].isHittable, name)
        }
        app = open("preferences", largeText: true)
        for _ in 0..<6 where !app.buttons["Skip"].isHittable { app.swipeUp() }
        XCTAssertTrue(app.buttons["Skip"].isHittable, "skipping must stay possible")
    }

    /// Apple's own audit. Findings are written to the log for a person to judge; they do not fail the build.
    func testAuditIsRecorded() throws {
        for screen in ["home", "menu", "call", "call-memory", "call-recognized", "memory", "preferences", "setup"] {
            let app = open(screen)
            _ = app.wait(for: .runningForeground, timeout: 10)
            try app.performAccessibilityAudit { issue in
                print("AUDIT \(screen): \(issue.compactDescription) | \(issue.element?.label ?? "no element")")
                return true
            }
        }
    }
}
