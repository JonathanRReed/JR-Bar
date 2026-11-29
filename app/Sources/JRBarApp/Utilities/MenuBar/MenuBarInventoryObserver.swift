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

    func watch(_ sources: [pid_t: Source]) {
        queue.async { [self] in
            for pid in Array(observers.keys) where sources[pid] == nil { remove(pid) }
            for (pid, source) in sources {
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
                let app = AXUIElementCreateApplication(pid)
                AXUIElementSetMessagingTimeout(app, 0.1)
                let bars = [source.bar].compactMap { $0 }
                let registrations = [
                    kAXCreatedNotification: [app] + bars,
                    kAXUIElementDestroyedNotification: bars + source.children,
                    kAXMovedNotification: source.pills,
                    kAXResizedNotification: source.pills,
                ]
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
