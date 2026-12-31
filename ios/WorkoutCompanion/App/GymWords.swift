import Foundation
import Speech

/// Example sentences that teach the phone's own recognizer how people talk while lifting, so that "log it" is not
/// written as "luggage". General lifting language only: nothing about the user and nothing the user said.
enum GymPhrases {
    /// Change this when the sentences change; the phone then learns again.
    static let version = "2"

    static let exercises = [
        "incline press", "incline dumbbell press", "bench press", "dumbbell press", "decline press", "shoulder press", "overhead press", "leg press",
        "squats", "front squats", "goblet squats", "deadlifts", "romanian deadlifts", "barbell rows", "dumbbell rows", "cable rows", "seated rows",
        "barbell curls", "dumbbell curls", "hammer curls", "preacher curls", "leg curls", "leg extensions", "tricep extensions", "lat pulldowns",
        "lateral raises", "calf raises", "hip thrusts", "lunges", "split squats", "dips", "pull ups", "chin ups", "cable flies", "shrugs",
    ]

    private static let small = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
                                "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
    private static let tens = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

    /// As it is spoken. The recognizer turns it into digits afterwards.
    static func words(_ number: Int) -> String {
        if number < 20 { return small[number] }
        if number < 100 { return tens[number / 10] + (number % 10 == 0 ? "" : " " + small[number % 10]) }
        return small[number / 100] + " hundred" + (number % 100 == 0 ? "" : " " + words(number % 100))
    }

    /// Every sentence once, with how often it counts. Weights and reps all count the same, so that no number is preferred.
    static func all() -> [(phrase: String, count: Int)] {
        var counts: [String: Int] = [:]
        func add(_ phrase: String, _ count: Int) { counts[phrase] = max(counts[phrase] ?? 0, count) }

        for phrase in ["log it", "log it for me", "log it please", "log that", "log that set", "save it", "save that", "save that set", "save that for me",
                       "keep it", "same weight", "same again", "same as the last one", "the same as last one", "same as before", "another set", "never mind", "scratch that",
                       "per hand", "per side", "in total"] {
            add(phrase, 40)
        }
        for phrase in ["yes", "no", "total", "it's per hand", "it's per side", "pounds", "kilograms", "how much rest is left", "what did i lift last time",
                       "is that a record", "stay quiet", "talk now", "tell me a story", "tell me a joke"] {
            add(phrase, 15)
        }
        for exercise in exercises {
            for start in ["i'm doing", "moving on to", "switching to", "next up is", "back to"] { add("\(start) \(exercise)", 10) }
            add("i'm doing \(exercise) now", 10)
            add("i finished \(exercise)", 10)
            add("that was \(exercise)", 5)
            add("what did i do last time on \(exercise)", 5)
        }
        let reps = Array(1...20)
        for count in reps {
            let said = count == 1 ? "one rep" : "\(words(count)) reps"
            add(said, 20)
            add("another set \(said)", 10)
            add("another \(said)", 5)
            add("same weight \(said)", 10)
            add("no it was \(said)", 5)
        }
        for weight in Array(stride(from: 5, through: 150, by: 5)) + Array(stride(from: 160, through: 400, by: 10)) + [135, 185, 225, 275, 315] {
            let heavy = "\(words(weight)) pounds"
            add(heavy, 10)
            add("i finished \(heavy)", 5)
            add("no it was \(heavy)", 5)
            add("actually it was \(words(weight))", 5)
            for count in reps where count > 1 {
                add("\(heavy) for \(words(count)) reps", 2)
                add("\(heavy) for \(words(count)) reps log it", 1)
            }
        }
        for (index, exercise) in exercises.enumerated() {  // whole sentences, with the numbers spread evenly
            for step in 0..<20 {
                let weight = 5 * (1 + (index * 7 + step * 3) % 30)
                add("i finished \(exercise) \(words(weight)) pounds for \(words(2 + (index + step) % 19)) reps", 3)
            }
        }
        return counts.map { (phrase: $0.key, count: $0.value) }.sorted { $0.phrase < $1.phrase }
    }
}

/// Builds the language model on this phone, in the background, and keeps it in the app's caches. Nothing is sent.
/// Everything works without it: if building fails, listening goes on as before.
final class GymLanguageModel: @unchecked Sendable {
    enum State: Equatable { case none, learning, ready, failed }
    static let shared = GymLanguageModel()

    private let lock = NSLock()
    private var current: State = .none
    private var made: SFSpeechLanguageModel.Configuration?
    private var why: String?

    /// Which step failed, so that the message says more than "off".
    struct Failed: Error {
        let step: String
        let cause: Error
    }

    var state: State {
        lock.lock(); defer { lock.unlock() }
        return current
    }

    var configuration: SFSpeechLanguageModel.Configuration? {
        lock.lock(); defer { lock.unlock() }
        return current == .ready ? made : nil
    }

    /// Why it is off: the step and Apple's error number. Never anything that was said.
    var problem: String? {
        lock.lock(); defer { lock.unlock() }
        return why
    }

    static func describe(_ error: Error) -> String {
        let failed = error as? Failed
        let cause = (failed?.cause ?? error) as NSError
        return "\(failed?.step ?? "build"): \(cause.domain) \(cause.code)"
    }

    /// Once per start of the app, with one more try if it fails.
    func prepare(attempts: Int = 2, pause: UInt64 = 5_000_000_000,
                 build: @escaping @Sendable () async throws -> SFSpeechLanguageModel.Configuration = GymLanguageModel.build) {
        lock.lock()
        let first = current == .none
        if first { current = .learning }
        lock.unlock()
        guard first else { return }
        Task.detached(priority: .utility) {
            var last = "not tried"
            for attempt in 1...max(attempts, 1) {
                do {
                    let result = try await build()
                    self.finish(result, nil)
                    return
                } catch {
                    last = GymLanguageModel.describe(error)
                    if attempt < attempts { try? await Task.sleep(nanoseconds: pause) }
                }
            }
            self.finish(nil, last)
        }
    }

    /// The recognizer keeps failing with it: go on without it until the app is started again.
    func giveUp() { finish(nil, "recognizer errors") }

    private func finish(_ result: SFSpeechLanguageModel.Configuration?, _ problem: String?) {
        lock.lock(); defer { lock.unlock() }
        why = problem
        made = result
        current = result == nil ? .failed : .ready
    }

    @Sendable static func build() async throws -> SFSpeechLanguageModel.Configuration {
        let files = FileManager.default
        let folder = try files.url(for: .cachesDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
            .appendingPathComponent("gym-words-\(GymPhrases.version)", isDirectory: true)
        try files.createDirectory(at: folder, withIntermediateDirectories: true)
        let sentences = folder.appendingPathComponent("sentences.bin")
        try? files.removeItem(at: sentences)
        let data = SFCustomLanguageModelData(locale: Locale(identifier: "en_US"), identifier: "dev.ywc.companion.gym-words", version: GymPhrases.version)
        for item in GymPhrases.all() {
            data.insert(phraseCount: SFCustomLanguageModelData.PhraseCount(phrase: item.phrase, count: item.count))
        }
        do { try await data.export(to: sentences) } catch { throw Failed(step: "export", cause: error) }
        let configuration = SFSpeechLanguageModel.Configuration(languageModel: folder.appendingPathComponent("model"),
                                                                vocabulary: folder.appendingPathComponent("vocabulary"))
        do {
            try await SFSpeechLanguageModel.prepareCustomLanguageModel(for: sentences, configuration: configuration)
        } catch { throw Failed(step: "prepare", cause: error) }
        return configuration
    }
}
