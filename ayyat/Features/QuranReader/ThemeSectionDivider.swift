import SwiftUI

/// Editorial section break shown above the first verse of each theme
/// range in the reader scroll. Visually a calm centred banner with
/// hair-line rules on either side of the heading and the ayah range
/// rendered as a small chip below.
///
/// Renders ONCE per theme range, never per verse. Tap opens a sheet
/// with the full QUL narrative summary.
struct ThemeSectionDivider: View {
    let theme: AyahTheme
    let onTapForDetail: (AyahTheme) -> Void

    var body: some View {
        Button {
            Haptics.light()
            onTapForDetail(theme)
        } label: {
            VStack(spacing: 10) {
                HStack(spacing: 12) {
                    rule
                    Image(systemName: "book.closed.fill")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(AyyatColors.primary.opacity(0.55))
                    rule
                }
                Text(theme.themeShort)
                    .font(.system(size: 15, weight: .semibold, design: .serif))
                    .foregroundStyle(AyyatColors.textPrimary)
                    .multilineTextAlignment(.center)
                    .lineSpacing(2)
                    .padding(.horizontal, 32)
                Text(theme.ayahRangeText)
                    .font(.system(size: 11, weight: .semibold, design: .rounded))
                    .foregroundStyle(AyyatColors.primary.opacity(0.85))
                    .monospacedDigit()
                    .padding(.horizontal, 9)
                    .padding(.vertical, 3)
                    .background(
                        Capsule().fill(AyyatColors.primary.opacity(0.10))
                    )
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 26)
            .padding(.horizontal, 20)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var rule: some View {
        Rectangle()
            .fill(AyyatColors.primary.opacity(0.25))
            .frame(height: 0.6)
    }
}
