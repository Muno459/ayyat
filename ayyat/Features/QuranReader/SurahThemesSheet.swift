import SwiftUI

/// A "table of contents" view for the surah, listing every tafsir-
/// derived theme as a tappable row. Tapping a row scrolls the reader
/// to the first ayah of that theme range and dismisses the sheet.
///
/// Tapping the disclosure chevron on a row instead expands it inline
/// to reveal the full QUL narrative summary — read in place without
/// leaving the TOC.
struct SurahThemesSheet: View {
    let chapter: Chapter
    let themes: [AyahTheme]
    let onJump: (String) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var expanded: Set<Int> = []

    var body: some View {
        NavigationStack {
            ScrollView {
                LazyVStack(spacing: 0) {
                    header
                    if themes.isEmpty {
                        emptyState
                    } else {
                        ForEach(Array(themes.enumerated()), id: \.element.id) { idx, theme in
                            row(theme: theme, isFirst: idx == 0)
                            if idx < themes.count - 1 {
                                Divider()
                                    .padding(.leading, 24)
                                    .foregroundStyle(AyyatColors.textSecondary.opacity(0.1))
                            }
                        }
                    }
                }
                .padding(.bottom, 32)
            }
            .background(AyyatColors.background)
            .navigationTitle("Contents")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }
                        .foregroundStyle(AyyatColors.primary)
                }
            }
        }
    }

    // MARK: - Header

    private var header: some View {
        VStack(spacing: 6) {
            Text(chapter.nameArabic)
                .font(.custom("Amiri", size: 30))
                .foregroundStyle(AyyatColors.primary)
            Text(chapter.nameSimple)
                .font(.system(size: 14, weight: .semibold))
                .tracking(2)
                .foregroundStyle(AyyatColors.textSecondary)
                .textCase(.uppercase)
            Text("\(themes.count) section\(themes.count == 1 ? "" : "s") · \(chapter.versesCount) ayāt")
                .font(.system(size: 11, weight: .medium, design: .rounded))
                .foregroundStyle(AyyatColors.textSecondary.opacity(0.7))
        }
        .padding(.top, 18)
        .padding(.bottom, 22)
        .frame(maxWidth: .infinity)
    }

    // MARK: - Row

    @ViewBuilder
    private func row(theme: AyahTheme, isFirst: Bool) -> some View {
        let isExpanded = expanded.contains(theme.id)
        VStack(alignment: .leading, spacing: 0) {
            Button {
                Haptics.light()
                onJump(theme.startVerseKey)
                dismiss()
            } label: {
                HStack(alignment: .top, spacing: 14) {
                    Text(theme.ayahRangeText)
                        .font(.system(size: 12, weight: .semibold, design: .rounded))
                        .foregroundStyle(AyyatColors.primary)
                        .monospacedDigit()
                        .frame(width: 58, alignment: .leading)
                        .padding(.top, 2)

                    VStack(alignment: .leading, spacing: 4) {
                        Text(theme.themeShort)
                            .font(.system(size: 15, weight: .medium))
                            .foregroundStyle(AyyatColors.textPrimary)
                            .multilineTextAlignment(.leading)
                            .fixedSize(horizontal: false, vertical: true)
                        if isExpanded {
                            Text(theme.themeFull)
                                .font(.system(size: 13))
                                .foregroundStyle(AyyatColors.textSecondary)
                                .lineSpacing(3)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.top, 4)
                                .transition(.opacity.combined(with: .move(edge: .top)))
                        }
                    }

                    Spacer(minLength: 0)

                    Button {
                        Haptics.selection()
                        withAnimation(.easeInOut(duration: 0.22)) {
                            if isExpanded {
                                expanded.remove(theme.id)
                            } else {
                                expanded.insert(theme.id)
                            }
                        }
                    } label: {
                        Image(systemName: isExpanded ? "chevron.up" : "info.circle")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(AyyatColors.textSecondary.opacity(0.6))
                            .frame(width: 26, height: 26)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 14)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
    }

    // MARK: - Empty

    private var emptyState: some View {
        VStack(spacing: 10) {
            Image(systemName: "book.closed")
                .font(.system(size: 28, weight: .light))
                .foregroundStyle(AyyatColors.textSecondary.opacity(0.4))
            Text("No themes for this surah")
                .font(.system(size: 14))
                .foregroundStyle(AyyatColors.textSecondary)
        }
        .padding(.vertical, 60)
        .frame(maxWidth: .infinity)
    }
}
