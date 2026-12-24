import JRBarCore
import JRBarUI
import SwiftUI

struct ToysPage: View {
    let store: SettingsStore
    var body: some View {
        SettingGroup(SurfaceWords.toys) {
            if let toys = store.toys {
                ForEach(toys.settingsToys, id: \.id) { toy in
                    SettingsFeatureRow(store: store, toy: toy)
                }
            }
        }
        .id(SettingsStore.groupAnchor(SurfaceWords.toys))
        if let toys = store.toys {
            SettingsGroup {
                SettingsRow("Holidays", subtitle: SettingsWords.holidays) {
                    Button("Options…") { store.sheet = .holidayOptions }
                    Toggle("Holidays", isOn: Binding(get: { toys.state.seasonal.enabled },
                                                    set: { toys.state.seasonal.enabled = $0 }))
                        .labelsHidden().toggleStyle(.switch)
                }
            }
            .id(SettingsStore.groupAnchor("Seasonal touches"))
        }
    }
}
