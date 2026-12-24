import JRBarCore
import JRBarUI
import SwiftUI

struct SettingsFeatureRow: View {
    let store: SettingsStore
    let toy: any Toy
    var title: String? = nil

    /// A failed status ("Couldn't hold the Mac awake") reads red, as it
    /// does on the card; every other status keeps the quiet amber.
    static func chipTint(_ status: ToyStatus) -> Color {
        if case .failed = status { return Tone.failure.color }
        return Tone.neutral.color
    }

    var body: some View {
        let name = title ?? toy.name
        SettingsRow(name, subtitle: toy.blurb) {
            if toy.id == "menuBar", toy.status.showsChip, store.isLive {
                Text(toy.status.text)
                    .foregroundStyle(Self.chipTint(toy.status))
                    .jrbarType(.caption)
                    .lineLimit(1)
            }
            Button("Options…") { store.openFeature(toy.id) }
                .accessibilityLabel("\(name) options")
            Toggle(name, isOn: Binding(get: { toy.isOn }, set: { toy.isOn = $0 }))
                .labelsHidden().toggleStyle(.switch)
        }
        .id(SettingsStore.cardAnchor(toy.id))
    }
}

extension SettingsStore {
    func openFeature(_ id: String) {
        sheet = .feature(id)
        expandedCards.insert(id)
    }
}
