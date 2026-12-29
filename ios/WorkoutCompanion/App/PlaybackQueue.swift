import Foundation

/// Order and cancellation of companion audio, separate from the audio hardware.
struct PlaybackQueue {
    struct Item: Equatable {
        let id: Int
        let utteranceID: String
        let pcm: Data
    }

    private(set) var items: [Item] = []
    private var stopped: Set<String> = []
    private var lastChunk: [String: Int] = [:]
    private var nextID = 0

    /// The item to schedule, or nil for audio that is stopped, repeated, out of order or unreadable.
    mutating func accept(_ chunk: AudioChunk) -> Item? {
        guard chunk.sampleRate == 24000, !stopped.contains(chunk.utteranceID),
              chunk.chunk > (lastChunk[chunk.utteranceID] ?? 0),
              let pcm = Data(base64Encoded: chunk.pcmBase64), !pcm.isEmpty, pcm.count % 2 == 0 else { return nil }
        lastChunk[chunk.utteranceID] = chunk.chunk
        nextID += 1
        let item = Item(id: nextID, utteranceID: chunk.utteranceID, pcm: pcm)
        items.append(item)
        return item
    }

    mutating func played(_ id: Int) {
        items.removeAll { $0.id == id }
    }

    /// Drops one reply. Returns what must be scheduled again after the player is flushed.
    mutating func stop(_ utteranceID: String) -> [Item] {
        stopped.insert(utteranceID)
        items.removeAll { $0.utteranceID == utteranceID }
        var renumbered: [Item] = []
        for item in items {
            nextID += 1  // a new id, so the flushed buffer's late completion cannot remove it
            renumbered.append(Item(id: nextID, utteranceID: item.utteranceID, pcm: item.pcm))
        }
        items = renumbered
        return renumbered
    }

    /// A new connection numbers its chunks afresh.
    mutating func reset() {
        items = []
        stopped = []
        lastChunk = [:]
    }
}
