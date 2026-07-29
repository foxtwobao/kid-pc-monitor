import Foundation

#if canImport(Darwin)
import Darwin
#elseif canImport(Glibc)
import Glibc
#endif

public enum ContinuousUptime {
    public static func now() -> TimeInterval {
        #if canImport(Darwin)
        var timebase = mach_timebase_info_data_t()
        mach_timebase_info(&timebase)
        return Double(mach_continuous_time()) * Double(timebase.numer) / Double(timebase.denom) / 1_000_000_000
        #elseif canImport(Glibc)
        var value = timespec()
        clock_gettime(CLOCK_BOOTTIME, &value)
        return TimeInterval(value.tv_sec) + TimeInterval(value.tv_nsec) / 1_000_000_000
        #else
        return ProcessInfo.processInfo.systemUptime
        #endif
    }
}
