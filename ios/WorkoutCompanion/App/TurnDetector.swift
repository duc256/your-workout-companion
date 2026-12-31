import Foundation

/// When has the user finished speaking? Ported from experiments/gemini-live/companion/turns.py.
/// English keyword rules tested on fixtures; not a claim about natural speech.
enum Completeness: Equatable {
    case complete, question, unsure, unfinished, hold

    var wait: Double {
        switch self {
        case .complete: return 0.7
        case .question: return 0.9
        case .unsure: return 1.5
        case .unfinished: return 4.0
        case .hold: return 8.0
        }
    }
}

enum SpeechRules {
    private static let ones = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(separator: " ").map(String.init)
    private static let tens = ["twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90]
    private static let dangling: Set<String> = ["a", "about", "an", "and", "at", "because", "but", "for", "i", "is", "just", "my", "of", "on", "or", "so", "the", "then", "to", "uh", "um", "was", "with"]
    private static let units: Set<String> = ["pound", "pounds", "lb", "lbs", "kg", "kilo", "kilos", "kilogram", "kilograms"]

    private static func has(_ text: String, _ pattern: String) -> Bool {
        text.range(of: pattern, options: .regularExpression) != nil
    }

    /// Lower-case words with spoken numbers turned into digits.
    static func tokens(_ text: String) -> [String] {
        let lowered = text.lowercased()
        let expression = try! NSRegularExpression(pattern: "\\d+(?:\\.\\d+)?|[a-z']+")
        let words = expression.matches(in: lowered, range: NSRange(lowered.startIndex..., in: lowered))
            .compactMap { Range($0.range, in: lowered).map { String(lowered[$0]) } }
        var result: [String] = []
        var index = 0
        while index < words.count {
            let word = words[index]
            if var value = tens[word] {
                if index + 1 < words.count, let one = ones.firstIndex(of: words[index + 1]), (1...9).contains(one) {
                    value += one
                    index += 1
                }
                result.append(String(value))
            } else if let number = ones.firstIndex(of: word) {
                result.append(String(number))
            } else {
                result.append(word)
            }
            index += 1
        }
        return result
    }

    private static func hasReps(_ words: [String]) -> Bool {
        for (index, word) in words.enumerated() where word.first?.isNumber == true {
            if index > 0, words[index - 1] == "for" || words[index - 1] == "by" { return true }
            if index + 1 < words.count, words[index + 1].hasPrefix("rep") { return true }
        }
        return false
    }

    static func completeness(_ text: String) -> Completeness {
        let lowered = text.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        let words = tokens(lowered)
        guard let last = words.last else { return .unfinished }
        if has(lowered, "\\b(hang on|hold on|wait a|let me think|one moment)\\b") { return .hold }
        if dangling.contains(last) || lowered.hasSuffix(",") || lowered.hasSuffix("-") || lowered.hasSuffix("...") {
            return .unfinished
        }
        if has(lowered, "\\b(stay quiet until|you can talk|stop the story|let us finish|that was in)\\b")
            || has(lowered, "\\bnot [\\w ]{1,20}[.!]?$|\\bnext[.!]?$|\\bgoing up to [\\w ]+pounds[.!]?$") {
            return .complete
        }
        // "I did 65 pounds" is not one of them: the reps usually follow after a breath.
        // Short commands and answers are over when they are said: "save that", "actually it was 65", "10 reps", "pounds".
        if has(words.joined(separator: " "), "^(?:(?:please|okay|yeah|yes|no) )?(?:(?:save|log|keep|lock) (?:that|it|this)(?: set| one)?|(?:actually |no |sorry )*(?:it was |make (?:it|that) )?\\d+(?:\\.\\d+)?(?: (?:pounds|lbs|lb|kilos|kilograms|kg|reps))?|(?:actually )?(?:pounds|kilograms|kilos|per (?:side|hand)|total|in total)|same (?:weight|again))(?: please| for me)?$")
            || has(lowered, "^(?:yes|yeah|yep|no|nope|okay)[.!]?$") {
            return .complete
        }
        if has(lowered, "\\b(finished|just did|did a|did three|another set|my \\w+ set)\\b") || !units.isDisjoint(with: words) {
            return hasReps(words) ? .complete : .unfinished
        }
        if has(lowered, "^(what|how|can|could|do|does|did|is|are|where|when|why|which|give|tell|remind)\\b") { return .question }
        return .unsure
    }
}

/// Recognition gives no "speech ended" event, so a pause in the changing text ends the utterance.
struct TurnDetector {
    struct Utterance: Equatable {
        let id: String
        let text: String
        let waitMs: Int
    }

    private var committed: [String] = []
    private var partial = ""
    private var changedAt: Double = 0
    private(set) var currentID: String?
    private let makeID: () -> String

    init(makeID: @escaping () -> String = { UUID().uuidString }) {
        self.makeID = makeID
    }

    var text: String {
        (committed + [partial]).filter { !$0.isEmpty }.joined(separator: " ")
    }

    var isEmpty: Bool { text.isEmpty }

    /// Returns the new utterance's id when speech starts.
    mutating func update(_ newText: String, now: Double) -> String? {
        let cleaned = newText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty, cleaned != partial else { return nil }
        partial = cleaned
        changedAt = now
        guard currentID == nil else { return nil }
        currentID = makeID()
        return currentID
    }

    /// The recognizer closed its segment (task limit or pause) before the utterance was over.
    mutating func segmentEnded() {
        if !partial.isEmpty { committed.append(partial) }
        partial = ""
    }

    mutating func poll(now: Double) -> Utterance? {
        guard let id = currentID, !isEmpty else { return nil }
        let waited = now - changedAt
        guard waited >= SpeechRules.completeness(text).wait else { return nil }
        let utterance = Utterance(id: id, text: text, waitMs: Int(waited * 1000))
        clear()
        return utterance
    }

    /// Mute, cancel, end of call: pending speech is dropped, never sent later.
    mutating func clear() {
        committed = []
        partial = ""
        currentID = nil
    }
}
