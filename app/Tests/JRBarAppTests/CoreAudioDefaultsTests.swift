import CoreAudio
import Testing
@testable import JRBarApp

/// The notch's audio surfaces read the default device and its facts
/// through one set of pure CoreAudio readers. Nothing here listens,
/// writes or depends on which device this Mac has.
@Suite("CoreAudio defaults")
struct CoreAudioDefaultsTests {
    @Test("an object CoreAudio does not know answers nil, never a zero value")
    func unknownObjectReadsNil() {
        let unknown = AudioObjectID(kAudioObjectUnknown)
        #expect(CoreAudioDefaults.name(of: unknown) == nil)
        #expect(CoreAudioDefaults.transport(of: unknown) == nil)
        #expect(CoreAudioDefaults.uid(of: unknown) == nil)
        #expect(CoreAudioDefaults.volume(of: unknown, scope: kAudioObjectPropertyScopeOutput) == nil)
        #expect(CoreAudioDefaults.muted(of: unknown, scope: kAudioObjectPropertyScopeOutput) == nil)
    }
}
