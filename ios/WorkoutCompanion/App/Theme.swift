import SwiftUI

/// Obsidian design tokens.
enum Theme {
    static let background = hex(0x09090B)
    static let surface = hex(0x191B21)
    static let raised = hex(0x22242B)
    static let border = hex(0x353840)
    static let steel = hex(0x555862)
    static let silver = hex(0xD9E2F0)
    static let text = hex(0xF2F4F8)
    static let secondary = hex(0xADB3BF)
    static let end = hex(0xB43A45)
    static let saved = hex(0x6FBF8B)
    static let warning = hex(0xE0A458)

    static let inset: CGFloat = 24
    static let corner: CGFloat = 18

    private static func hex(_ value: UInt32) -> Color {
        Color(red: Double((value >> 16) & 0xFF) / 255, green: Double((value >> 8) & 0xFF) / 255,
              blue: Double(value & 0xFF) / 255)
    }
}

struct Card: ViewModifier {
    func body(content: Content) -> some View {
        content
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(16)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: Theme.corner))
            .overlay(RoundedRectangle(cornerRadius: Theme.corner).stroke(Theme.border, lineWidth: 1))
    }
}

extension View {
    func card() -> some View { modifier(Card()) }

    /// Obsidian behind a List or Form.
    func obsidianList() -> some View {
        scrollContentBackground(.hidden)
            .background(Theme.background.ignoresSafeArea())
            .foregroundStyle(Theme.text)
            .tint(Theme.silver)
    }
}
