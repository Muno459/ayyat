import SwiftUI

/// Bottom sheet shown when the user taps a section divider in the
/// reader. Displays the QUL-vetted full narrative summary plus the
/// LLM-generated topical tags as small chips. Pure context — no
/// navigation actions; tap-outside or pull-down to dismiss.
struct ThemeDetailSheet: View {
    let theme: AyahTheme

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                header
                Divider()
                    .padding(.vertical, 2)
                Text(theme.themeFull)
                    .font(.system(size: 16))
                    .foregroundStyle(AyyatColors.textPrimary)
                    .lineSpacing(5)
                    .fixedSize(horizontal: false, vertical: true)
                if !theme.tags.isEmpty {
                    tagsCloud
                }
            }
            .padding(.horizontal, 22)
            .padding(.top, 12)
            .padding(.bottom, 30)
        }
        .background(AyyatColors.background)
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("About this passage")
                .font(.system(size: 12, weight: .semibold))
                .tracking(1.5)
                .foregroundStyle(AyyatColors.textSecondary)
                .textCase(.uppercase)
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(theme.themeShort)
                    .font(.system(size: 22, weight: .semibold, design: .serif))
                    .foregroundStyle(AyyatColors.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Text(theme.ayahRangeText)
                    .font(.system(size: 12, weight: .semibold, design: .rounded))
                    .foregroundStyle(AyyatColors.primary)
                    .monospacedDigit()
                    .padding(.horizontal, 9).padding(.vertical, 3)
                    .background(Capsule().fill(AyyatColors.primary.opacity(0.10)))
            }
        }
    }

    private var tagsCloud: some View {
        FlowLayout(spacing: 6) {
            ForEach(theme.tags, id: \.self) { tag in
                Text(tag)
                    .font(.system(size: 11, weight: .medium, design: .rounded))
                    .foregroundStyle(AyyatColors.textSecondary)
                    .padding(.horizontal, 8).padding(.vertical, 4)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(AyyatColors.textSecondary.opacity(0.08))
                    )
            }
        }
        .padding(.top, 4)
    }
}

/// Lightweight wrap-flow layout for tag chips. Native SwiftUI
/// `FlowLayout` only exists on iOS 18+; we implement a minimal one so
/// we can deploy to 17.4 (per `project.yml`).
private struct FlowLayout: Layout {
    let spacing: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var rowHeight: CGFloat = 0
        var totalHeight: CGFloat = 0
        var rowWidth: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if rowWidth + size.width > maxWidth {
                totalHeight += rowHeight + spacing
                rowHeight = size.height
                rowWidth = size.width + spacing
            } else {
                rowHeight = max(rowHeight, size.height)
                rowWidth += size.width + spacing
            }
        }
        totalHeight += rowHeight
        return CGSize(width: maxWidth.isFinite ? maxWidth : rowWidth, height: totalHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + spacing
                rowHeight = 0
            }
            view.place(
                at: CGPoint(x: x, y: y),
                proposal: ProposedViewSize(width: size.width, height: size.height)
            )
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}
