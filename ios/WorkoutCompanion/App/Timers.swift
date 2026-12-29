import Foundation
import UserNotifications

protocol TimerNotifying {
    func schedule(timerID: Int, after seconds: Double)
    func cancel(timerID: Int)
}

struct LocalNotifications: TimerNotifying {
    func requestPermission() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    func schedule(timerID: Int, after seconds: Double) {
        guard seconds >= 1 else { return }
        let content = UNMutableNotificationContent()
        content.title = "Rest is up"
        content.sound = .default
        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: seconds, repeats: false)
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "rest-\(timerID)", content: content, trigger: trigger))
    }

    func cancel(timerID: Int) {
        UNUserNotificationCenter.current().removePendingNotificationRequests(withIdentifiers: ["rest-\(timerID)"])
    }
}

/// The phone owns the countdown. It uses a monotonic clock and does not need the network.
struct RestTimers {
    private var deadlines: [Int: Double] = [:]
    private var reported: Set<Int> = []
    private let now: () -> Double
    private let notifier: TimerNotifying

    init(notifier: TimerNotifying, now: @escaping () -> Double) {
        self.notifier = notifier
        self.now = now
    }

    var remaining: Double? {
        deadlines.values.max().map { max($0 - now(), 0) }
    }

    /// One timer per call: a new one replaces the old one, also if the server's word about the old one is late.
    mutating func started(_ id: Int, seconds: Double) {
        guard deadlines[id] == nil else { return }
        for old in deadlines.keys { notifier.cancel(timerID: old) }
        deadlines = [id: now() + seconds]
        notifier.schedule(timerID: id, after: seconds)
    }

    mutating func ended(_ id: Int) {
        deadlines[id] = nil
        reported.remove(id)
        notifier.cancel(timerID: id)
    }

    /// Timers to report now. Each is reported once per connection.
    mutating func due(connected: Bool) -> [Int] {
        guard connected else { return [] }
        let ids = deadlines.filter { $0.value <= now() && !reported.contains($0.key) }.map(\.key).sorted()
        reported.formUnion(ids)
        return ids
    }

    /// After a reconnect: what the server still lists as running is authoritative.
    mutating func reconcile(_ running: [RunningTimer], wallClock: Date) {
        let alive = Set(running.map(\.timerID))
        for id in deadlines.keys where !alive.contains(id) { ended(id) }
        reported = []
        for timer in running where deadlines[timer.timerID] == nil {
            // This app forgot it (it was closed): the server says what is left. Only an older server leaves an estimate.
            if let left = timer.remainingMs {
                started(timer.timerID, seconds: min(max(Double(left) / 1000, 0), Double(timer.seconds)))
            } else {
                let elapsed = Self.date(timer.createdAt).map { wallClock.timeIntervalSince($0) } ?? 0
                started(timer.timerID, seconds: max(Double(timer.seconds) - max(elapsed, 0), 0))
            }
        }
    }

    mutating func removeAll() {
        for id in Array(deadlines.keys) { ended(id) }
    }

    static func date(_ text: String) -> Date? {
        let whole = text.replacingOccurrences(of: "\\.\\d+", with: "", options: .regularExpression)
        return ISO8601DateFormatter().date(from: whole)
    }
}
