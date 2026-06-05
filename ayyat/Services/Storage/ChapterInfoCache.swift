import Foundation

/// On-disk cache for Quran Foundation chapter info (the `short_text`
/// orientation paragraph plus the long `text` body).
///
/// Why this exists: the surah header shows QF's human-authored
/// `short_text` inline, the moment a surah opens. We don't want that
/// to require a network round-trip every time, and we want it to work
/// offline once seen. So the first fetch writes the full ChapterInfo
/// to the caches directory as JSON, keyed by chapter + language;
/// subsequent opens read from disk instantly.
///
/// This caches HUMAN-authored QF content only — there is deliberately
/// no AI-generated surah summary in this app. The source of every word
/// here is one tap away in `ChapterInfoSheet` (attributed to QF).
@MainActor
enum SharedChapterInfoCache {
    static let shared = ChapterInfoCache()
}

@MainActor
final class ChapterInfoCache {
    private let cacheDir: URL
    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()

    /// In-memory layer so repeated opens in one session skip even the
    /// disk read. Keyed identically to the on-disk files.
    private var memory: [String: ChapterInfo] = [:]

    init() {
        let fm = FileManager.default
        let appCache = fm.urls(for: .cachesDirectory, in: .userDomainMask).first!
        cacheDir = appCache.appendingPathComponent("chapter_info", isDirectory: true)
        try? fm.createDirectory(at: cacheDir, withIntermediateDirectories: true)
    }

    private func key(chapter: Int, language: String) -> String {
        "\(chapter)_\(language)"
    }

    private func fileURL(chapter: Int, language: String) -> URL {
        cacheDir.appendingPathComponent("\(key(chapter: chapter, language: language)).json")
    }

    /// Cached info if present (memory first, then disk). nil on miss.
    func load(chapter: Int, language: String) -> ChapterInfo? {
        let k = key(chapter: chapter, language: language)
        if let hit = memory[k] { return hit }
        let url = fileURL(chapter: chapter, language: language)
        guard let data = try? Data(contentsOf: url),
              let info = try? decoder.decode(ChapterInfo.self, from: data)
        else { return nil }
        memory[k] = info
        return info
    }

    /// Write-through: store in memory and on disk. Failures are
    /// non-fatal — a cache miss next time just re-fetches.
    func store(_ info: ChapterInfo, chapter: Int, language: String) {
        let k = key(chapter: chapter, language: language)
        memory[k] = info
        if let data = try? encoder.encode(info) {
            try? data.write(to: fileURL(chapter: chapter, language: language), options: .atomic)
        }
    }
}
