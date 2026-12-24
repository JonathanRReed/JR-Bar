import AppKit
import CoreAudio
import CoreMediaIO
import JRBarCore
import OSLog

/// The privacy dots and the call fact: whether another app is capturing
/// from a microphone, or a camera is live, somewhere on the machine.
/// Property listeners make a reading land the moment it changes —
/// CoreAudio's `IsRunningInput` on every audio process (re-armed when
/// processes come and go) and CoreMediaIO's `IsRunningSomewhere` on
/// every camera (re-armed when cameras come and go) — with a slow poll
/// kept only as the safety net. Alive only while something takes the
/// reading: a surface that draws the dots, or the daemon's presence
/// report; with neither, no reader is held.
///
/// The mic answer is `MicrophoneCapture` — the one the sounds and the
/// menu-bar mic trigger ask too: a process other than JR-Bar running
/// input from a real input device. Not the default input's
/// `IsRunningSomewhere`, which is device-wide: AirPods playing music
/// are one device with both directions, and read as a call.
/// The camera's is the CoreMediaIO pattern:
/// `kCMIOHardwarePropertyDevices` enumerated, then
/// `kCMIODevicePropertyDeviceIsRunningSomewhere` per device — the
/// camera daemon flips it for FaceTime and Continuity lenses alike, and
/// for the card's own Mirror row too (it IS the camera in use).
///
/// Both reads are observation only: no device is opened, no consent is
/// asked, no frame or sample is ever seen. A refused read answers
/// quiet — a dot that can't be checked is simply not drawn.
@MainActor
final class NotchSensorMonitor {
    /// The safety-net poll — the listeners carry the edges; this only
    /// catches a device whose listener the system never fired.
    static let interval: TimeInterval = 60
    private nonisolated static let latency = OSSignposter(subsystem: "devin.jrbar", category: "privacy-sensors")

    /// The latest reading — written only on change, so the toy sees
    /// edges, not ticks.
    private(set) var state = NotchSensorState()
    var onChange: (@MainActor (NotchSensorState) -> Void)?

    private(set) var timer: Timer?
    private(set) var running = false

    private let listenerAPI: HALPropertyListeners.API
    private lazy var scanner = NotchSensorScanner(api: listenerAPI) { [weak self] in
        MainActor.assumeIsolated { self?.queuePoll() }
    }
    /// A poll already queued for this turn — a burst of edges (a call
    /// app starting its IO touches several processes at once) reads once.
    private var pollQueued = false
    private var generation: UInt64 = 0
    /// The reads and the listener re-arming are IPC to the audio and
    /// camera daemons — some 20 ms, every edge and every safety tick, and
    /// any short-lived process that touches audio is an edge — so they run
    /// here, never on the main thread. Tests stand in their own reader.
    nonisolated let readQueue = DispatchQueue(label: "jrbar.notch-sensors", qos: .utility)
    var reader: (@Sendable () -> NotchSensorState)?
    var scheduleRecovery: (Timer) -> Void = { RunLoop.main.add($0, forMode: .common) }
    /// A read on its way; an edge meanwhile asks for one more after it.
    private var readInFlight = false
    private var readAgain = false

    /// How many listeners are armed — the tests' window on the
    /// re-arming.
    var armedListenerCount: Int {
        let scanner = scanner
        return readQueue.sync { scanner.listeners.count }
    }

    init(listenerAPI: HALPropertyListeners.API = .live) {
        self.listenerAPI = listenerAPI
    }

    isolated deinit { stop() }

    func start() {
        guard !running else { return }
        running = true
        poll()
        let timer = Timer(timeInterval: Self.interval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.running else { return }
                self.poll()
            }
        }
        timer.tolerance = 10
        self.timer = timer
        scheduleRecovery(timer)
    }

    func stop() {
        if running {
            let scanner = scanner
            readQueue.async { scanner.listeners.reconcile([]) }
        }
        running = false
        generation &+= 1
        pollQueued = false
        timer?.invalidate()
        timer = nil
        // An edge queued during the in-flight read is dropped too —
        // otherwise the next start would run one redundant poll.
        readAgain = false
        // A stopped monitor reports quiet — a parked island's dots die
        // with it rather than linger stale.
        state = NotchSensorState()
    }

    /// One read on the next main-queue turn, however many edges asked.
    private func queuePoll() {
        guard running, !pollQueued else { return }
        pollQueued = true
        let generation = self.generation
        DispatchQueue.main.async { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.generation == generation else { return }
                self.pollQueued = false
                if self.running { self.poll() }
            }
        }
    }

    private func poll() {
        guard running else { return }
        guard !readInFlight else {
            readAgain = true
            return
        }
        readInFlight = true
        let read = reader
        let scanner = scanner
        let generation = self.generation
        readQueue.async { [weak self] in
            let interval = Self.latency.beginInterval("Privacy sensor read", id: Self.latency.makeSignpostID())
            let scanned = scanner.scan()
            let reading = read?() ?? scanned
            Self.latency.endInterval("Privacy sensor read", interval)
            DispatchQueue.main.async { [weak self] in
                MainActor.assumeIsolated { self?.land(reading, generation: generation) }
            }
        }
    }

    /// A read came back: an edge if it changed anything, and the read an
    /// edge asked for while it was out.
    private func land(_ reading: NotchSensorState, generation: UInt64) {
        readInFlight = false
        guard running else { return }
        if generation == self.generation, reading != state {
            state = reading
            onChange?(reading)
        }
        if readAgain {
            readAgain = false
            poll()
        }
    }

    /// The two reads as one snapshot.
    nonisolated static func read() -> NotchSensorState {
        NotchSensorState(microphoneInUse: microphoneInUse(),
                         cameraInUse: cameraInUse())
    }

    /// Whether another app is capturing from a microphone
    /// (`MicrophoneCapture`) — CoreAudio reads, no mic permission needed
    /// (running state isn't capture).
    nonisolated static func microphoneInUse() -> Bool {
        MicrophoneCapture.isLive()
    }

    /// Whether any camera is running somewhere. A machine with no
    /// cameras — or a read the system refuses — answers false.
    nonisolated static func cameraInUse() -> Bool { cameraInUse(cameraDevices()) }

    nonisolated static func cameraInUse(_ devices: [CMIOObjectID]) -> Bool {
        var runningAddress = CMIOObjectPropertyAddress(
            mSelector: CMIOObjectPropertySelector(kCMIODevicePropertyDeviceIsRunningSomewhere),
            mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
            mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain))
        for device in devices {
            var value: UInt32 = 0
            var used = UInt32(MemoryLayout<UInt32>.size)
            if CMIOObjectGetPropertyData(device, &runningAddress, 0, nil,
                                         used, &used, &value) == noErr, value != 0 {
                return true
            }
        }
        return false
    }

    // MARK: Who is listening

    /// The processes capturing from a microphone right now — the same
    /// processes that light the dot (`MicrophoneCapture`), so a
    /// visualizer's tap is never named beside the call. Observation
    /// only, like the dot: no device is opened. Empty when the system
    /// refuses the read.
    nonisolated static func microphoneClientPIDs() -> [pid_t] {
        MicrophoneCapture.capturingPIDs()
    }

    /// The names of what holds the mic: the app's own name, a helper
    /// process's owning app where macOS says (a browser's audio helper
    /// reads as the browser), else the executable's name. JR-Bar itself
    /// is never listed.
    nonisolated static func microphoneClientNames() -> [String] {
        let me = ProcessInfo.processInfo.processIdentifier
        return microphoneClientPIDs().filter { $0 != me }.compactMap { pid in
            if let app = NSRunningApplication(processIdentifier: pid) {
                return app.localizedName ?? app.bundleURL?.deletingPathExtension().lastPathComponent
            }
            var buffer = [UInt8](repeating: 0, count: 256)
            let length = proc_name(pid, &buffer, UInt32(buffer.count))
            guard length > 0 else { return nil }
            let name = String(decoding: buffer.prefix(Int(length)), as: UTF8.self)
            return name.isEmpty ? nil : name
        }
    }

    /// Every camera CoreMediaIO lists — empty on a machine with none, or
    /// a read the system refuses.
    nonisolated static func cameraDevices() -> [CMIOObjectID] {
        var listAddress = CMIOObjectPropertyAddress(
            mSelector: CMIOObjectPropertySelector(kCMIOHardwarePropertyDevices),
            mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
            mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain))
        var size: UInt32 = 0
        let system = CMIOObjectID(kCMIOObjectSystemObject)
        guard CMIOObjectGetPropertyDataSize(system, &listAddress, 0, nil, &size) == noErr,
              size >= UInt32(MemoryLayout<CMIOObjectID>.size) else { return [] }
        var devices = [CMIOObjectID](
            repeating: CMIOObjectID(kCMIOObjectUnknown),
            count: Int(size) / MemoryLayout<CMIOObjectID>.size)
        guard CMIOObjectGetPropertyData(system, &listAddress, 0, nil,
                                        size, &size, &devices) == noErr else { return [] }
        return devices.filter { $0 != CMIOObjectID(kCMIOObjectUnknown) }
    }
}

/// The monitor's half on `readQueue`, and only ever touched there: one
/// pass lists the audio processes and cameras once, arms a listener on
/// each, then reads them. Listeners go first, so a mic that starts during
/// the pass is either read or heard.
private final class NotchSensorScanner: @unchecked Sendable {
    let listeners: HALPropertyListeners

    init(api: HALPropertyListeners.API, changed: @escaping @Sendable () -> Void) {
        listeners = HALPropertyListeners(api: api) { _ in changed() }
    }

    func scan() -> NotchSensorState {
        let lists: Set<HALPropertyListeners.Key> = [
            .init(system: .audio, object: AudioObjectID(kAudioObjectSystemObject),
                  selector: kAudioHardwarePropertyProcessObjectList),
            .init(system: .camera, object: CMIOObjectID(kCMIOObjectSystemObject),
                  selector: UInt32(kCMIOHardwarePropertyDevices)),
        ]
        if listeners.count == 0 { listeners.reconcile(lists) }
        let me = getpid()
        let processes = MicrophoneCapture.processObjects().map { (object: $0, pid: MicrophoneCapture.pid(of: $0)) }
        let cameras = NotchSensorMonitor.cameraDevices()
        var desired = lists
        for process in processes where process.pid != me {
            desired.insert(.init(system: .audio, object: process.object, selector: kAudioProcessPropertyIsRunningInput,
                                 processID: process.pid))
        }
        for device in cameras {
            desired.insert(.init(system: .camera, object: device,
                                 selector: UInt32(kCMIODevicePropertyDeviceIsRunningSomewhere)))
        }
        listeners.reconcile(desired)
        let clients = MicrophoneCapture.clients(processes, skipping: me)
        return NotchSensorState(microphoneInUse: MicrophoneCapture.isLive(clients, ownPID: me),
                                cameraInUse: NotchSensorMonitor.cameraInUse(cameras))
    }
}
