// Read-only accessibility preflight for an isolated QQ desktop session.
import AppKit
import ApplicationServices

let arguments = Array(CommandLine.arguments.dropFirst())
let usage = """
Usage:
  qq-ax-structure --preflight
  qq-ax-structure --probe-test-account PID --confirm-isolated-test-account
"""
let encoder = JSONEncoder()
encoder.outputFormatting = [.sortedKeys]

func report<T: Encodable>(_ value: T) {
    if let data = try? encoder.encode(value), let line = String(data: data, encoding: .utf8) {
        print(line)
    }
}

struct Probe: Codable {
    var trusted = true
    var windows = 0
    var nodes = 0
    var roles: [String: Int] = [:]
    var identifierAdvertised = 0
    var writableEditors = 0
    var pressableButtons = 0
    var windowStatus: Int32 = 0
    var timeLimitReached = false
    var structureLimitReached = false
}

func value(of name: String, from element: AXUIElement) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &result) == .success else {
        return nil
    }
    return result
}

if arguments == ["--preflight"] {
    report(["trusted": AXIsProcessTrusted()])
    exit(0)
}

guard arguments.count == 3, arguments[0] == "--probe-test-account",
      let pid = Int32(arguments[1]), pid > 0,
      arguments[2] == "--confirm-isolated-test-account" else {
    FileHandle.standardError.write(Data((usage + "\n").utf8))
    exit(2)
}

guard AXIsProcessTrusted() else {
    report(["trusted": false])
    exit(3)
}

guard NSRunningApplication(processIdentifier: pid)?.bundleIdentifier == "com.tencent.qq" else {
    report(["error": "target is not the official QQ bundle"])
    exit(4)
}

let app = AXUIElementCreateApplication(pid)
_ = AXUIElementSetMessagingTimeout(app, 0.2)
let started = ProcessInfo.processInfo.systemUptime
let known = Set([
    "AXWindow", "AXWebArea", "AXGroup", "AXList", "AXTable", "AXRow", "AXCell",
    "AXTextField", "AXTextArea", "AXStaticText", "AXButton", "AXScrollArea",
    "AXOutline", "AXSplitGroup", "AXToolbar",
])
let editors = Set(["AXTextField", "AXTextArea"])
var probe = Probe()
var count = 0
let windowStatus = AXUIElementGetAttributeValueCount(app, kAXWindowsAttribute as CFString, &count)
probe.windowStatus = windowStatus.rawValue
probe.windows = windowStatus == .success ? count : 0
guard windowStatus == .success, count > 0 else {
    report(probe)
    exit(5)
}
var windowArray: CFArray?
let boundedWindowCount = min(4, count)
let windowFetch = AXUIElementCopyAttributeValues(app, kAXWindowsAttribute as CFString,
                                                 0, boundedWindowCount, &windowArray)
probe.windowStatus = windowFetch.rawValue
guard windowFetch == .success, let windows = windowArray as? [AXUIElement] else {
    report(probe)
    exit(5)
}
probe.structureLimitReached = boundedWindowCount != count
var queue = windows.map { ($0, 0) }
var next = 0
let maxNodes = 300
while next < queue.count, probe.nodes < maxNodes {
    if ProcessInfo.processInfo.systemUptime - started > 4 {
        probe.timeLimitReached = true
        break
    }
    let (element, depth) = queue[next]
    next += 1
    probe.nodes += 1
    let rawRole = value(of: kAXRoleAttribute, from: element) as? String ?? ""
    let role = known.contains(rawRole) ? rawRole : "other"
    probe.roles[role, default: 0] += 1
    if editors.contains(role) {
        var settable = DarwinBoolean(false)
        if AXUIElementIsAttributeSettable(element, kAXValueAttribute as CFString, &settable)
            == .success, settable.boolValue {
            probe.writableEditors += 1
        }
    }
    if role == "AXButton" {
        var actions: CFArray?
        if AXUIElementCopyActionNames(element, &actions) == .success,
           let names = actions as? [String], names.contains(kAXPressAction) {
            probe.pressableButtons += 1
        }
    }
    if role != "AXStaticText" {
        var attributes: CFArray?
        if AXUIElementCopyAttributeNames(element, &attributes) == .success,
           let names = attributes as? [String], names.contains(kAXIdentifierAttribute) {
            probe.identifierAdvertised += 1
        }
    }
    guard depth < 15 else {
        probe.structureLimitReached = true
        continue
    }
    var childrenCount = 0
    guard AXUIElementGetAttributeValueCount(element, kAXChildrenAttribute as CFString, &childrenCount)
        == .success, childrenCount > 0 else {
        continue
    }
    let boundedCount = min(childrenCount, 48, maxNodes - queue.count)
    if boundedCount < childrenCount {
        probe.structureLimitReached = true
    }
    guard boundedCount > 0 else { continue }
    var children: CFArray?
    if AXUIElementCopyAttributeValues(element, kAXChildrenAttribute as CFString, 0, boundedCount,
                                      &children) == .success, let nodes = children as? [AXUIElement] {
        queue.append(contentsOf: nodes.map { ($0, depth + 1) })
    }
}
report(probe)
