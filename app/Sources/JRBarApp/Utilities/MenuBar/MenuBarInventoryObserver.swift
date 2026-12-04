import AppKit
import ApplicationServices

/// Registers elements the inventory already read. No second AX walk is
/// needed, and only changed elements cause registration calls.
final class MenuBarInventoryObserver: @unchecked Sendable {
    struct Source: @unchecked Sendable {
        let bar: AXUIElement?
        let children: [AXUIElement]
        let pills: [AXUIElement]
    }

    private let queue = DispatchQueue(label: "jrbar.menu-inventory-observer", qos: .utility)
    private var observers: [pid_t: AXObserver] = [:]
    private var elements: [pid_t: [String: [AXUIElement]]] = [:]

    static func changes(from old: [AXUIElement], to new: [AXUIElement])
        -> (removed: [AXUIElement], added: [AXUIElement]) {
        (old.filter { element in !new.contains { CFEqual(element, $0) } },
         new.filter { element in !old.contains { CFEqual(element, $0) } })
    }

    static func registrations(for source: Source, coverIndices: Set<Int> = []) -> [String: [AXUIElement]] {
        let elements = [source.bar].compactMap { $0 } + source.children
        let covered = source.children.enumerated().compactMap { index, element in
            coverIndices.contains(index) ? element : nil
        }
        let geometry = source.pills + covered
        return [
            kAXCreatedNotification: elements,
            kAXUIElementDestroyedNotification: elements,
            kAXMovedNotification: geometry,
            kAXResizedNotification: geometry,
        ]
    }

    func watch(_ sources: [pid_t: Source], coverTargets: [pid_t: Set<Int>]) {
        queue.async { [self] in
            for pid in Array(observers.keys) where sources[pid]?.bar == nil { remove(pid) }
            for (pid, source) in sources where source.bar != nil {
                if observers[pid] == nil {
                    var observer: AXObserver?
                    let callback: AXObserverCallback = { _, _, _, _ in
                        DispatchQueue.main.async { MenuBarItemLister.noteBarActivity() }
                    }
                    guard AXObserverCreate(pid, callback, &observer) == .success, let observer else { continue }
                    observers[pid] = observer
                    CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .commonModes)
                }
                guard let observer = observers[pid] else { continue }
                let registrations = Self.registrations(for: source, coverIndices: coverTargets[pid] ?? [])
                for (name, current) in registrations {
                    let delta = Self.changes(from: elements[pid]?[name] ?? [], to: current)
                    for element in delta.removed {
                        _ = AXObserverRemoveNotification(observer, element, name as CFString)
                    }
                    for element in delta.added {
                        _ = AXObserverAddNotification(observer, element, name as CFString, nil)
                    }
                }
                elements[pid] = registrations
            }
        }
    }

    func stop() {
        queue.async { [self] in
            for pid in Array(observers.keys) { remove(pid) }
        }
    }

    private func remove(_ pid: pid_t) {
        elements.removeValue(forKey: pid)
        guard let observer = observers.removeValue(forKey: pid) else { return }
        CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .commonModes)
    }
}
