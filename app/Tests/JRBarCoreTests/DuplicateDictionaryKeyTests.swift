import Foundation
import Testing
@testable import JRBarCore

struct DuplicateDictionaryKeyTests {
    @Test("EffectDefinition with duplicate parameter names does not crash")
    func duplicateParameterNames() throws {
        let json = Data("""
        {
          "id": "dup-effect",
          "name": "Duplicate Params",
          "parameters": [
            { "name": "speed", "default": 1.0 },
            { "name": "speed", "default": 2.0 }
          ]
        }
        """.utf8)
        let effect = try JSONDecoder().decode(EffectDefinition.self, from: json)
        let defaults = effect.defaultParameters
        #expect(defaults["speed"] == 1)
    }

    @Test("EffectDefinition with two parameters missing name does not crash")
    func twoMissingParameterNames() throws {
        let json = Data("""
        {
          "id": "missing-names",
          "name": "Unnamed Params",
          "parameters": [
            { "default": 0.5 },
            { "default": 1.5 }
          ]
        }
        """.utf8)
        let effect = try JSONDecoder().decode(EffectDefinition.self, from: json)
        let defaults = effect.defaultParameters
        #expect(defaults == ["?": 0.5])
    }
}
