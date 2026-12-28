import Foundation

public func daysRemainingInYear(on date: Date, calendar: Calendar) -> Int {
    calendar.range(of: .day, in: .year, for: date)!.count - calendar.ordinality(of: .day, in: .year, for: date)!
}
