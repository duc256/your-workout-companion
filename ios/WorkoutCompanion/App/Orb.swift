import SwiftUI

/// Loudness of the companion audio being rendered, smoothed so the orb does not flicker.
enum LevelMeter {
    static func next(_ current: Double, rms: Float) -> Double {
        let target = min(max(Double(rms) * 6, 0), 1)
        let value = current + (target - current) * (target > current ? 0.5 : 0.2)
        return value < 0.01 ? 0 : value
    }

    static func rms(_ samples: UnsafeBufferPointer<Float>) -> Float {
        guard !samples.isEmpty else { return 0 }
        return (samples.reduce(0) { $0 + $1 * $1 } / Float(samples.count)).squareRoot()
    }
}

/// Separate from the call model, so audio levels redraw only the orb.
@MainActor
final class VoiceLevel: ObservableObject {
    @Published private(set) var level: Double = 0

    func add(rms: Float) {
        let next = LevelMeter.next(level, rms: rms)
        if next != level { level = next }
    }

    func reset() { level = 0 }
}

/// The Living Energy orb. Still unless a reply is being prepared (barely) or heard (with its loudness).
struct OrbView: View {
    var level: Double = 0
    var preparing = false
    var diameter: CGFloat = 190
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var activity: Double {
        if reduceMotion { return 0 }
        return level > 0 ? level : (preparing ? 0.08 : 0)
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: activity == 0)) { context in
            let time = context.date.timeIntervalSinceReferenceDate
            Canvas { canvas, size in
                draw(&canvas, size: size, time: time)
            }
        }
        // Room for the halo and for growing while speaking, so the layout around it never moves.
        .frame(width: diameter * 1.4, height: diameter * 1.4)
        .scaleEffect(reduceMotion ? 1 : 1 + 0.25 * level)
        .opacity(reduceMotion && level > 0 ? 0.82 : 1)
        .accessibilityHidden(true)
    }

    private func draw(_ canvas: inout GraphicsContext, size: CGSize, time: Double) {
        let center = CGPoint(x: size.width / 2, y: size.height / 2)
        let radius = diameter / 2
        let halo = Path(ellipseIn: CGRect(x: 0, y: 0, width: size.width, height: size.height))
        canvas.fill(halo, with: .radialGradient(
            Gradient(colors: [Theme.silver.opacity(0.20), Theme.silver.opacity(0.05), .clear]),
            center: center, startRadius: radius * 0.4, endRadius: size.width / 2))

        let speed = level > 0 ? 2.6 : 0.7
        for curve in 0..<6 {
            let offset = Double(curve) * 1.05
            var path = Path()
            for step in 0...120 {
                let angle = Double(step) / 120 * 2 * Double.pi
                // The first two terms are the resting shape; the last moves only with activity.
                let wave = 0.055 * sin(3 * angle + offset * 2) + 0.03 * sin(5 * angle - offset)
                    + 0.12 * activity * sin(4 * angle + time * speed + offset)
                let distance = radius * (0.86 + wave)
                let point = CGPoint(x: center.x + distance * cos(angle + offset * 0.2),
                                    y: center.y + distance * sin(angle + offset * 0.2))
                if step == 0 { path.move(to: point) } else { path.addLine(to: point) }
            }
            path.closeSubpath()
            canvas.stroke(path, with: .linearGradient(
                Gradient(colors: [Theme.silver.opacity(0.9), Theme.steel.opacity(0.35), Theme.silver.opacity(0.6)]),
                startPoint: CGPoint(x: center.x - radius, y: center.y - radius),
                endPoint: CGPoint(x: center.x + radius, y: center.y + radius)), lineWidth: 1.4)
        }
    }
}
