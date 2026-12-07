import AppKit
import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

@MainActor
@Suite("Dock native preview render proofs", .serialized, .renderProofAppearance)
struct DockNativePreviewRenderProofTests {
    static let now = Date(timeIntervalSince1970: 1_800_000_000)
    static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        return calendar
    }

    static func event(_ title: String = "Design review", after: TimeInterval = 600,
                      allDay: Bool = false, location: String? = "Room 4") -> ShelfCalendarModel.Event {
        ShelfCalendarModel.Event(title: title, start: now.addingTimeInterval(after),
            end: now.addingTimeInterval(after + 3600), url: nil, isAllDay: allDay,
            calendarColor: .init(red: 0.25, green: 0.5, blue: 0.9), location: location)
    }

    static func state(_ mode: String) -> DockCalendarPreview.State {
        switch mode {
        case "none": return .events([])
        case "all-day": return .events([event("Project day", after: -600, allDay: true)])
        case "ongoing": return .events([event(after: -600), event("Planning", after: 4000)])
        case "many": return .events((0..<12).map { event("Event \($0 + 1)", after: Double($0) * 4000) })
        case "long-title": return .events([event("Review the complete presentation and prepare the final illustrations for the afternoon workshop", location: "A very long location that should not be squeezed into this compact calendar preview card")])
        case "no-access": return .noAccess
        default: return .loading
        }
    }

    @Test("calendar content handles ended, all-day, ongoing, many and long events")
    func eventStates() {
        let ended = Self.event("Ended", after: -7200)
        let ongoing = Self.event("Ongoing", after: -600)
        let allDay = Self.event("All day", allDay: true)
        let rows = DockCalendarCard.upcoming([ended, allDay, ongoing], now: Self.now)
        #expect(rows.map(\.title) == ["Ongoing", "All day"])
        #expect(DockCalendarCard.upcoming([], now: Self.now).isEmpty)
        #expect(DockCalendarCard.upcoming((0..<20).map { Self.event(after: Double($0) * 600) }, now: Self.now).count == 6)
        #expect(DockCalendarCard.timeLine(allDay, now: Self.now, calendar: Self.utc) == "All day")
        #expect(DockCalendarCard.timeLine(ongoing, now: Self.now, calendar: Self.utc).hasPrefix("Now until "))
        let long = Self.event("A long title remains intact", location: String(repeating: "Location ", count: 20))
        #expect(long.title == "A long title remains intact")
        #expect(long.shortLocation == nil)
        #expect(Self.event(location: "Room 4").shortLocation == "Room 4")
        #expect(Self.event(location: "Floor 1\nRoom 4").shortLocation == nil)
        let overnight = ShelfCalendarModel.Event(title: "Overnight", start: Self.now.addingTimeInterval(-86_400),
            end: Self.now.addingTimeInterval(3600), url: nil, isAllDay: true)
        #expect(DockCalendarCard.isToday(overnight, now: Self.now, calendar: Self.utc))
        #expect(DockCalendarCard.timeLine(overnight, now: Self.now, calendar: Self.utc) == "All day")
    }
}
