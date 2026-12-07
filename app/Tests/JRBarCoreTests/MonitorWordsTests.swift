import Foundation
import Testing
@testable import JRBarCore

@Suite("Monitor words")
struct MonitorWordsTests {
    @Test func rawReasonsBecomeSentences() {
        #expect(MonitorWords.reason("something nobody planned for") == MonitorWords.sentence)
    }

    @Test func everyReasonIsASentenceWithoutSocketWords() {
        let raws = ["core closed the socket", "core sent no hello within 5 s", "Connection refused",
                    "Broken pipe", "Operation timed out", "refusing socket owned by uid 501",
                    "Permission denied", "stopped", "", "EOF"]
        for raw in raws {
            let words = MonitorWords.reason(raw)
            #expect(words.hasSuffix("."), "\(raw) -> \(words)")
            #expect(words.first?.isUppercase == true, "\(raw) -> \(words)")
            for jargon in ["socket closed", "core ", "hello", "errno", "uid ", "EOF"] {
                #expect(!words.contains(jargon), "\(raw) -> \(words)")
            }
        }
    }

    @Test func errorsWithoutTheirOwnWordsReadAsTheMonitorSentence() {
        struct Opaque: Error {}
        #expect(MonitorWords.reason(Opaque() as Error) == MonitorWords.sentence)
    }
}
